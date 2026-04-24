"""
File Transfer Routes - Full fixed version with all helper functions included
"""

import os
import mimetypes
import base64
from pathlib import Path
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional heavy dependencies – degrade gracefully if not installed
# ---------------------------------------------------------------------------
try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False
    logger.warning("Pillow not installed – image thumbnails disabled")

try:
    import ffmpeg
    _FFMPEG_AVAILABLE = True
except ImportError:
    _FFMPEG_AVAILABLE = False
    logger.warning("ffmpeg-python not installed – video thumbnails disabled")

# ---------------------------------------------------------------------------
# Blueprints
# ---------------------------------------------------------------------------
transfer_bp = Blueprint('transfer', __name__)
pc_transfer_bp = Blueprint('pc_transfer', __name__)

# ---------------------------------------------------------------------------
# Configuration constants
# ---------------------------------------------------------------------------
ALLOWED_EXTENSIONS = {
    'txt', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
    'jpg', 'jpeg', 'png', 'gif', 'bmp', 'svg', 'webp', 'heic', 'raw',
    'mp3', 'mp4', 'avi', 'mov', 'wav', 'flac', 'm4a', 'mkv', 'wmv',
    'zip', 'rar', '7z', 'tar', 'gz', 'bz2',
    'json', 'xml', 'csv', 'log', 'py', 'js', 'html', 'css', 'md',
}

ALLOWED_DOWNLOAD_EXTENSIONS = {
    'txt', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
    'jpg', 'jpeg', 'png', 'gif', 'bmp', 'svg', 'webp',
    'mp3', 'mp4', 'avi', 'mov', 'wav', 'flac',
    'zip', 'rar', '7z', 'tar', 'gz',
    'json', 'xml', 'csv', 'log',
}

MAX_FILE_SIZE_BYTES = 1024 * 1024 * 1024        # 1 GB
MAX_DOWNLOAD_FILE_SIZE_MB = 1024                 # 1 GB
MAX_FILES_PER_REQUEST = 10

DEFAULT_UPLOAD_DIR = str(Path.home() / "Downloads" / "PhoneUploads")
THUMBNAIL_DIR = str(Path(DEFAULT_UPLOAD_DIR) / "thumbnails")

# Create thumbnail directory on import
Path(THUMBNAIL_DIR).mkdir(parents=True, exist_ok=True)


# ===========================================================================
# Helper functions
# ===========================================================================

def ensure_upload_directory(directory: str = DEFAULT_UPLOAD_DIR) -> None:
    """Create the upload directory (and parents) if it doesn't exist."""
    Path(directory).mkdir(parents=True, exist_ok=True)


def is_allowed_file(filename: str) -> bool:
    """Return True when the file extension is in ALLOWED_EXTENSIONS."""
    if '.' not in filename:
        return False
    ext = filename.rsplit('.', 1)[1].lower()
    return ext in ALLOWED_EXTENSIONS


def format_file_size(size_bytes: int) -> str:
    """Return a human-readable file size string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 ** 3:
        return f"{size_bytes / (1024 ** 2):.1f} MB"
    else:
        return f"{size_bytes / (1024 ** 3):.2f} GB"


def get_file_size_mb(path) -> float:
    """Return file size in megabytes."""
    try:
        return Path(path).stat().st_size / (1024 * 1024)
    except OSError:
        return 0.0


def get_disk_space(directory: str) -> dict | None:
    """Return total / used / free disk space for *directory* in GB."""
    try:
        stat = os.statvfs(directory) if hasattr(os, 'statvfs') else None
        if stat:
            total = stat.f_frsize * stat.f_blocks
            free = stat.f_frsize * stat.f_bavail
            used = total - free
        else:
            # Windows fallback via shutil
            import shutil
            total, used, free = shutil.disk_usage(directory)

        return {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "total_gb": round(total / (1024 ** 3), 2),
            "used_gb": round(used / (1024 ** 3), 2),
            "free_gb": round(free / (1024 ** 3), 2),
            "usage_percent": round(used / total * 100, 1) if total else 0,
        }
    except Exception as e:
        logger.error(f"Error getting disk space for {directory}: {e}")
        return None


def is_safe_path(path_str: str) -> bool:
    """
    Return True when *path_str* exists on the filesystem and is accessible.
    On Windows we also accept drive roots (e.g. "C:\\").
    """
    try:
        p = Path(path_str)
        # Allow drive roots on Windows
        if os.name == 'nt' and len(str(p)) <= 3 and str(p)[1:] in (':\\', ':/'):
            return p.exists()
        return p.exists()
    except Exception:
        return False


def get_available_drives() -> list[dict]:
    """
    Return a list of available drives / mount points with disk usage info.
    Works on both Windows and Unix-like systems.
    """
    drives = []

    if os.name == 'nt':
        # Windows: iterate A-Z
        import string
        for letter in string.ascii_uppercase:
            drive_path = f"{letter}:\\"
            if Path(drive_path).exists():
                info = get_disk_space(drive_path) or {}
                drives.append({
                    "name": f"Drive {letter}:",
                    "path": drive_path,
                    "total_gb": info.get("total_gb"),
                    "free_gb": info.get("free_gb"),
                    "usage_percent": info.get("usage_percent"),
                })
    else:
        # Unix: read /proc/mounts or fall back to common mount points
        mount_points = ["/"]
        try:
            with open("/proc/mounts", "r") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].startswith("/"):
                        mp = parts[1]
                        if mp not in mount_points and Path(mp).exists():
                            mount_points.append(mp)
        except FileNotFoundError:
            pass

        for mp in mount_points:
            info = get_disk_space(mp) or {}
            drives.append({
                "name": mp,
                "path": mp,
                "total_gb": info.get("total_gb"),
                "free_gb": info.get("free_gb"),
                "usage_percent": info.get("usage_percent"),
            })

    return drives


def generate_image_thumbnail(file_path: str, thumbnail_path: str) -> bool:
    """Generate a JPEG thumbnail for an image file. Requires Pillow."""
    if not _PIL_AVAILABLE:
        return False
    try:
        with Image.open(file_path) as img:
            img.thumbnail((200, 200))
            img.save(thumbnail_path, "JPEG")
        return True
    except Exception as e:
        logger.error(f"Error generating image thumbnail: {e}")
        return False


def generate_video_thumbnail(file_path: str, thumbnail_path: str) -> bool:
    """Generate a JPEG thumbnail for a video file. Requires ffmpeg-python."""
    if not _FFMPEG_AVAILABLE:
        return False
    try:
        (
            ffmpeg
            .input(file_path, ss=1)
            .output(thumbnail_path, vframes=1, format='image2', vcodec='mjpeg')
            .overwrite_output()
            .run(quiet=True)
        )
        return True
    except Exception as e:
        logger.error(f"Error generating video thumbnail: {e}")
        return False


# ===========================================================================
# Shared status endpoint
# ===========================================================================

@transfer_bp.route('/file-transfer/status', methods=['GET'])
def get_transfer_status():
    """Get file transfer server status."""
    try:
        return jsonify({
            "status": "active",
            "version": "2.0-enhanced-multidrive",
            "features": [
                "upload", "download", "directory_management",
                "disk_space", "file_validation", "multi_drive_support",
            ],
            "allowedExtensions": list(ALLOWED_EXTENSIONS),
            "defaultDirectory": DEFAULT_UPLOAD_DIR,
            "maxFileSize": f"{MAX_FILE_SIZE_BYTES // (1024 * 1024)}MB",
            "supportedOperations": [
                "upload_files", "get_directories", "create_directory",
                "get_disk_space", "browse_all_drives",
            ],
        })
    except Exception as e:
        logger.error(f"Error getting transfer status: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


# ===========================================================================
# PC-to-Phone Transfer Routes
# ===========================================================================

@pc_transfer_bp.route('/pc-transfer/drives', methods=['GET'])
def get_drives():
    """Get all available drives / mount points."""
    try:
        drives = get_available_drives()
        return jsonify({
            "status": "success",
            "drives": drives,
            "total_drives": len(drives),
            "os_type": "windows" if os.name == 'nt' else "unix",
        })
    except Exception as e:
        logger.error(f"Error getting drives: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/browse', methods=['GET'])
def browse_directories():
    """Browse PC directories. Returns drives list when path is empty."""
    try:
        path = request.args.get('path', '')

        # No path → return drives
        if not path:
            drives = get_available_drives()
            return jsonify({
                "status": "success",
                "currentPath": "",
                "parentPath": None,
                "drives": drives,
                "directories": [],
                "files": [],
                "totalDirectories": 0,
                "totalFiles": 0,
                "isRoot": True,
            })

        if not is_safe_path(path):
            return jsonify({
                "status": "error",
                "error": "Path does not exist or is not accessible",
            }), 404

        target_path = Path(path)

        if not target_path.is_dir():
            return jsonify({"status": "error", "error": "Path is not a directory"}), 400

        directories = []
        files = []

        try:
            for item in target_path.iterdir():
                try:
                    if item.is_dir():
                        directories.append({
                            "name": item.name,
                            "path": str(item),
                            "type": "directory",
                            "modified": datetime.fromtimestamp(item.stat().st_mtime).isoformat(),
                        })
                    elif item.is_file():
                        file_stat = item.stat()
                        file_ext = item.suffix.lower().lstrip('.')
                        files.append({
                            "name": item.name,
                            "path": str(item),
                            "type": "file",
                            "size": file_stat.st_size,
                            "sizeFormatted": format_file_size(file_stat.st_size),
                            "extension": file_ext,
                            "downloadable": (
                                file_ext in ALLOWED_DOWNLOAD_EXTENSIONS
                                and get_file_size_mb(item) <= MAX_DOWNLOAD_FILE_SIZE_MB
                            ),
                            "modified": datetime.fromtimestamp(file_stat.st_mtime).isoformat(),
                            "mimeType": mimetypes.guess_type(str(item))[0] or 'application/octet-stream',
                        })
                except (OSError, PermissionError):
                    continue
        except PermissionError:
            return jsonify({"status": "error", "error": "Permission denied to read directory"}), 403

        directories.sort(key=lambda x: x['name'].lower())
        files.sort(key=lambda x: x['name'].lower())

        # Determine parent path
        if os.name == 'nt':
            parent_path = "" if len(str(target_path)) <= 3 else str(target_path.parent)
        else:
            parent_path = "" if str(target_path) == "/" else str(target_path.parent)

        return jsonify({
            "status": "success",
            "currentPath": str(target_path),
            "parentPath": parent_path,
            "directories": directories,
            "files": files,
            "totalDirectories": len(directories),
            "totalFiles": len(files),
            "isRoot": False,
        })

    except Exception as e:
        logger.error(f"Error browsing directories: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/file-info', methods=['POST'])
def get_file_info():
    """Get metadata for one or more files."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"status": "error", "error": "No JSON data"}), 400

        file_paths = data.get('paths', [])
        if not file_paths:
            return jsonify({"status": "error", "error": "No paths provided"}), 400

        if len(file_paths) > MAX_FILES_PER_REQUEST:
            return jsonify({
                "status": "error",
                "error": f"Too many files. Maximum is {MAX_FILES_PER_REQUEST}",
            }), 400

        file_info_list = []
        total_size = 0
        downloadable_count = 0

        for file_path in file_paths:
            try:
                if not is_safe_path(file_path):
                    continue
                path = Path(file_path)
                if not path.is_file():
                    continue

                file_stat = path.stat()
                file_size = file_stat.st_size
                file_ext = path.suffix.lower().lstrip('.')
                size_mb = get_file_size_mb(path)

                is_downloadable = (
                    file_ext in ALLOWED_DOWNLOAD_EXTENSIONS
                    and size_mb <= MAX_DOWNLOAD_FILE_SIZE_MB
                )

                thumbnail_url = None
                if file_ext in {'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp',
                                 'mp4', 'avi', 'mov', 'mkv', 'wmv'}:
                    encoded_path = base64.urlsafe_b64encode(str(path).encode()).decode()
                    thumbnail_url = f"/file-transfer/thumbnail?file_path={encoded_path}"

                file_info = {
                    "path": str(path),
                    "name": path.name,
                    "type": "file",
                    "size": file_size,
                    "sizeFormatted": format_file_size(file_size),
                    "sizeMb": round(size_mb, 2),
                    "extension": file_ext,
                    "downloadable": is_downloadable,
                    "modified": datetime.fromtimestamp(file_stat.st_mtime).isoformat(),
                    "mimeType": mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
                    "thumbnailUrl": thumbnail_url,
                }

                if is_downloadable:
                    downloadable_count += 1
                    total_size += file_size

                file_info_list.append(file_info)

            except (OSError, PermissionError) as e:
                logger.warning(f"Cannot access {file_path}: {e}")
                continue

        return jsonify({
            "status": "success",
            "files": file_info_list,
            "summary": {
                "totalFiles": len(file_info_list),
                "downloadableFiles": downloadable_count,
                "totalSize": total_size,
                "totalSizeFormatted": format_file_size(total_size),
                "maxFileSizeMb": MAX_DOWNLOAD_FILE_SIZE_MB,
                "allowedExtensions": list(ALLOWED_DOWNLOAD_EXTENSIONS),
            },
        })

    except Exception as e:
        logger.error(f"Error getting file info: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/download', methods=['POST'])
def download_files():
    """Prepare download URLs for requested files."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"status": "error", "error": "No JSON data"}), 400

        file_paths = data.get('paths', [])
        if not file_paths:
            return jsonify({"status": "error", "error": "No paths provided"}), 400

        download_info = []

        for file_path in file_paths:
            try:
                if not is_safe_path(file_path):
                    download_info.append({"path": file_path, "status": "error", "error": "Access denied"})
                    continue

                path = Path(file_path)
                if not path.is_file():
                    download_info.append({"path": file_path, "status": "error", "error": "File not found"})
                    continue

                file_ext = path.suffix.lower().lstrip('.')
                size_mb = get_file_size_mb(path)

                if file_ext not in ALLOWED_DOWNLOAD_EXTENSIONS:
                    download_info.append({
                        "path": file_path,
                        "status": "error",
                        "error": f"File type '.{file_ext}' not allowed",
                    })
                    continue

                if size_mb > MAX_DOWNLOAD_FILE_SIZE_MB:
                    download_info.append({
                        "path": file_path,
                        "status": "error",
                        "error": f"File too large ({size_mb:.1f} MB > {MAX_DOWNLOAD_FILE_SIZE_MB} MB)",
                    })
                    continue

                encoded_path = base64.urlsafe_b64encode(file_path.encode()).decode()
                download_url = f"/pc-transfer/download-file/{encoded_path}"
                file_stat = path.stat()

                download_info.append({
                    "path": file_path,
                    "name": path.name,
                    "status": "ready",
                    "download_url": download_url,
                    "size": file_stat.st_size,
                    "size_formatted": format_file_size(file_stat.st_size),
                    "mime_type": mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
                })

            except Exception as e:
                logger.error(f"Error preparing {file_path}: {e}")
                download_info.append({"path": file_path, "status": "error", "error": str(e)})

        successful = [d for d in download_info if d.get("status") == "ready"]

        return jsonify({
            "status": "success" if successful else "partial",
            "downloads": download_info,
            "summary": {
                "total_requested": len(file_paths),
                "ready_for_download": len(successful),
                "errors": len(download_info) - len(successful),
            },
        })

    except Exception as e:
        logger.error(f"Error preparing downloads: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/download-file/<encoded_path>', methods=['GET'])
def download_file(encoded_path):
    """Stream a single file to the client."""
    try:
        try:
            file_path = base64.urlsafe_b64decode(encoded_path.encode()).decode()
        except Exception:
            return jsonify({"error": "Invalid encoded path"}), 400

        if not is_safe_path(file_path):
            return jsonify({"error": "Access denied"}), 403

        path = Path(file_path)
        if not path.is_file():
            return jsonify({"error": "File not found"}), 404

        file_ext = path.suffix.lower().lstrip('.')
        if file_ext not in ALLOWED_DOWNLOAD_EXTENSIONS:
            return jsonify({"error": "File type not allowed"}), 403

        if get_file_size_mb(path) > MAX_DOWNLOAD_FILE_SIZE_MB:
            return jsonify({"error": "File too large"}), 413

        mime_type = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'

        return send_file(
            str(path),
            as_attachment=True,
            download_name=path.name,
            mimetype=mime_type,
        )

    except Exception as e:
        logger.error(f"Error downloading file: {e}")
        return jsonify({"error": str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/quick-access', methods=['GET'])
def get_quick_access_folders():
    """Return drives plus common home sub-folders."""
    try:
        home = Path.home()
        quick_folders = []

        # Drives first
        for drive in get_available_drives():
            quick_folders.append({
                "name": drive["name"],
                "path": drive["path"],
                "type": "drive",
                "file_count": 0,
                "dir_count": 0,
                "accessible": True,
                "storage_info": {
                    "total_gb": drive.get("total_gb"),
                    "free_gb": drive.get("free_gb"),
                    "usage_percent": drive.get("usage_percent"),
                },
            })

        # Common home folders
        common_paths = [
            ("Home", home),
            ("Desktop", home / "Desktop"),
            ("Documents", home / "Documents"),
            ("Downloads", home / "Downloads"),
            ("Pictures", home / "Pictures"),
            ("Videos", home / "Videos"),
            ("Music", home / "Music"),
        ]

        for name, folder_path in common_paths:
            if folder_path.exists() and folder_path.is_dir():
                try:
                    items = list(folder_path.iterdir())
                    file_count = sum(1 for i in items if i.is_file())
                    dir_count = sum(1 for i in items if i.is_dir())
                    accessible = True
                except PermissionError:
                    file_count = dir_count = 0
                    accessible = False

                quick_folders.append({
                    "name": name,
                    "path": str(folder_path),
                    "type": "folder",
                    "file_count": file_count,
                    "dir_count": dir_count,
                    "accessible": accessible,
                })

        return jsonify({
            "status": "success",
            "folders": quick_folders,
            "home_path": str(home),
            "drives_count": sum(1 for f in quick_folders if f["type"] == "drive"),
        })

    except Exception as e:
        logger.error(f"Error getting quick access: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


# ===========================================================================
# Thumbnail endpoint (shared)
# ===========================================================================

@transfer_bp.route('/file-transfer/thumbnail', methods=['GET'])
def get_thumbnail():
    """Generate and return a thumbnail for an image or video file."""
    try:
        encoded_path = request.args.get('file_path', '')
        if not encoded_path:
            return jsonify({"error": "No file_path provided"}), 400

        try:
            file_path = base64.urlsafe_b64decode(encoded_path.encode()).decode()
        except Exception:
            return jsonify({"error": "Invalid encoded path"}), 400

        if not is_safe_path(file_path):
            return jsonify({"error": "Access denied"}), 403

        path = Path(file_path)
        if not path.is_file():
            return jsonify({"error": "File not found"}), 404

        file_ext = path.suffix.lower().lstrip('.')
        thumb_name = base64.urlsafe_b64encode(str(path).encode()).decode()[:50] + ".jpg"
        thumb_path = str(Path(THUMBNAIL_DIR) / thumb_name)

        if not Path(thumb_path).exists():
            if file_ext in {'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp'}:
                ok = generate_image_thumbnail(str(path), thumb_path)
            elif file_ext in {'mp4', 'avi', 'mov', 'mkv', 'wmv'}:
                ok = generate_video_thumbnail(str(path), thumb_path)
            else:
                return jsonify({"error": "Unsupported file type for thumbnail"}), 400

            if not ok:
                return jsonify({"error": "Could not generate thumbnail"}), 500

        return send_file(thumb_path, mimetype='image/jpeg')

    except Exception as e:
        logger.error(f"Error generating thumbnail: {e}")
        return jsonify({"error": str(e)}), 500


# ===========================================================================
# Phone-to-PC Upload Routes
# ===========================================================================

@transfer_bp.route('/file-transfer/directories', methods=['GET'])
def get_directories():
    """List writable directories available for phone uploads."""
    try:
        home_dir = Path.home()
        directories = []

        ensure_upload_directory()
        directories.append({
            "name": "Phone Uploads",
            "path": DEFAULT_UPLOAD_DIR,
            "exists": True,
            "writable": True,
        })

        common_dirs = [
            ("Downloads", home_dir / "Downloads"),
            ("Documents", home_dir / "Documents"),
            ("Pictures", home_dir / "Pictures"),
            ("Videos", home_dir / "Videos"),
            ("Music", home_dir / "Music"),
            ("Desktop", home_dir / "Desktop"),
        ]

        for name, dir_path in common_dirs:
            if dir_path.exists() and dir_path.is_dir():
                try:
                    test_file = dir_path / ".write_test"
                    test_file.touch()
                    test_file.unlink()
                    writable = True
                except (PermissionError, OSError):
                    writable = False

                directories.append({
                    "name": name,
                    "path": str(dir_path),
                    "exists": True,
                    "writable": writable,
                })

        return jsonify({
            "status": "success",
            "directories": directories,
            "homeDirectory": str(home_dir),
        })

    except Exception as e:
        logger.error(f"Error getting directories: {e}")
        return jsonify({
            "status": "error",
            "error": str(e),
            "directories": [],
            "homeDirectory": str(Path.home()),
        }), 500


@transfer_bp.route('/file-transfer/upload', methods=['POST'])
def upload_files():
    """Handle multi-file uploads from a phone."""
    try:
        if 'files' not in request.files:
            return jsonify({"status": "error", "error": "No files field in request"}), 400

        files = request.files.getlist('files')
        target_directory = request.form.get('target_directory', DEFAULT_UPLOAD_DIR)

        ensure_upload_directory(target_directory)
        target_path = Path(target_directory)

        uploaded_files = []
        skipped_files = []
        errors = []

        for file in files:
            if not file.filename:
                continue

            try:
                if not is_allowed_file(file.filename):
                    skipped_files.append({"filename": file.filename, "reason": "File type not allowed"})
                    continue

                filename = secure_filename(file.filename)
                if not filename:
                    filename = f"uploaded_file_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

                # Avoid overwriting existing files
                file_path = target_path / filename
                counter = 1
                stem = Path(filename).stem
                suffix = Path(filename).suffix

                while file_path.exists():
                    file_path = target_path / f"{stem}_{counter}{suffix}"
                    counter += 1

                file.save(str(file_path))
                file_size = file_path.stat().st_size

                uploaded_files.append({
                    "originalName": file.filename,
                    "savedName": file_path.name,
                    "path": str(file_path),
                    "size": file_size,
                    "sizeFormatted": format_file_size(file_size),
                })
                logger.info(f"Uploaded: {file_path.name} ({file_size} bytes)")

            except Exception as e:
                logger.error(f"Error uploading {file.filename}: {e}")
                errors.append(f"Error uploading {file.filename}: {e}")

        if uploaded_files:
            status = "success"
            message = f"Successfully uploaded {len(uploaded_files)} file(s)"
        elif skipped_files:
            status = "partial"
            message = f"All {len(skipped_files)} file(s) were skipped (unsupported type)"
        else:
            status = "error"
            message = "No files were uploaded"

        response_data = {
            "status": status,
            "message": message,
            "uploadedFiles": uploaded_files,
            "skippedFiles": skipped_files,
            "targetDirectory": target_directory,
            "totalUploaded": len(uploaded_files),
            "totalSkipped": len(skipped_files),
        }
        if errors:
            response_data["errors"] = errors

        return jsonify(response_data)

    except Exception as e:
        logger.error(f"Error in upload endpoint: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@transfer_bp.route('/file-transfer/create-directory', methods=['POST'])
def create_directory():
    """Create a new sub-directory inside the user's home directory."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"status": "error", "error": "No JSON data provided"}), 400

        if data.get('action') != 'create_directory':
            return jsonify({"status": "error", "error": "Invalid action"}), 400

        directory_data = data.get('data', {})
        path_str = directory_data.get('path', '')

        if not path_str:
            return jsonify({"status": "error", "error": "No path provided"}), 400

        target_path = Path(path_str)
        home_path = Path.home()

        # Security: must be inside home directory
        try:
            target_path.resolve().relative_to(home_path.resolve())
        except ValueError:
            return jsonify({"status": "error", "error": "Directory must be within user home directory"}), 403

        target_path.mkdir(parents=True, exist_ok=True)

        return jsonify({"status": "success", "message": f"Directory created: {path_str}"})

    except Exception as e:
        logger.error(f"Error creating directory: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@transfer_bp.route('/file-transfer/disk-space', methods=['GET'])
def get_disk_space_info():
    """Return disk space information for a given directory."""
    try:
        directory = request.args.get('directory', DEFAULT_UPLOAD_DIR)
        dir_path = Path(directory)

        if not dir_path.exists():
            dir_path = Path(DEFAULT_UPLOAD_DIR)
            ensure_upload_directory()

        space_info = get_disk_space(str(dir_path))
        if space_info is None:
            return jsonify({"status": "error", "error": "Could not retrieve disk space information"}), 500

        return jsonify({"status": "success", "directory": str(dir_path), **space_info})

    except Exception as e:
        logger.error(f"Error getting disk space: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500
