"""
File Transfer Routes - Universal thumbnail support for all file types.

Thumbnail endpoint:
  GET /pc-transfer/thumbnail?path=<base64-encoded-absolute-path>

Returns a 200×200 JPEG for every file type:
  • Images  → real resized preview        (needs Pillow)
  • Videos  → frame at t=1s               (needs Pillow + ffmpeg-python)
  • Audio / Documents / Archives / Code
             → coloured placeholder with
               a short type label         (needs Pillow; pure-bytes fallback otherwise)

The Flutter client can always use `thumbnailUrl` – it will never get a 404.
"""

import os
import io
import hashlib
import mimetypes
import base64
import string
import shutil
from pathlib import Path
from flask import Blueprint, request, jsonify, send_file, Response
from werkzeug.utils import secure_filename
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional dependencies
# ---------------------------------------------------------------------------
try:
    from PIL import Image, ImageDraw, ImageFont
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False
    logger.warning("Pillow not installed – thumbnails will use minimal placeholders")

try:
    import ffmpeg
    _FFMPEG_AVAILABLE = True
except ImportError:
    _FFMPEG_AVAILABLE = False
    logger.warning("ffmpeg-python not installed – video thumbnails will use placeholders")

# ---------------------------------------------------------------------------
# Blueprints
# ---------------------------------------------------------------------------
transfer_bp    = Blueprint('transfer',    __name__)
pc_transfer_bp = Blueprint('pc_transfer', __name__)

# ---------------------------------------------------------------------------
# Extension sets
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

IMAGE_EXTENSIONS   = {'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'heic', 'raw', 'svg', 'tiff', 'tif'}
VIDEO_EXTENSIONS   = {'mp4', 'avi', 'mov', 'mkv', 'wmv', 'm4v', 'flv', 'webm', '3gp'}
AUDIO_EXTENSIONS   = {'mp3', 'wav', 'flac', 'm4a', 'aac', 'ogg', 'wma', 'opus'}
DOC_EXTENSIONS     = {'pdf', 'doc', 'docx', 'odt', 'rtf', 'txt', 'md'}
SHEET_EXTENSIONS   = {'xls', 'xlsx', 'csv', 'ods'}
SLIDE_EXTENSIONS   = {'ppt', 'pptx', 'odp'}
ARCHIVE_EXTENSIONS = {'zip', 'rar', '7z', 'tar', 'gz', 'bz2'}
CODE_EXTENSIONS    = {'py', 'js', 'ts', 'html', 'css', 'json', 'xml', 'log', 'sh', 'c', 'cpp', 'java'}

# ---------------------------------------------------------------------------
# Limits & paths
# ---------------------------------------------------------------------------
THUMBNAIL_SIZE            = (200, 200)
MAX_FILE_SIZE_BYTES       = 1024 * 1024 * 1024
MAX_DOWNLOAD_FILE_SIZE_MB = 1024
MAX_FILES_PER_REQUEST     = 10

DEFAULT_UPLOAD_DIR = str(Path.home() / "Downloads" / "PhoneUploads")
THUMBNAIL_DIR      = str(Path(DEFAULT_UPLOAD_DIR) / ".thumbnails")

Path(THUMBNAIL_DIR).mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Placeholder palette  {category: (bg_hex, fg_hex, short_label)}
# ---------------------------------------------------------------------------
_PALETTE = {
    'image':   ('#4A90D9', '#FFFFFF', 'IMG'),
    'video':   ('#E74C3C', '#FFFFFF', 'VID'),
    'audio':   ('#9B59B6', '#FFFFFF', 'AUD'),
    'pdf':     ('#E67E22', '#FFFFFF', 'PDF'),
    'doc':     ('#2980B9', '#FFFFFF', 'DOC'),
    'sheet':   ('#27AE60', '#FFFFFF', 'XLS'),
    'slide':   ('#F39C12', '#FFFFFF', 'PPT'),
    'archive': ('#795548', '#FFFFFF', 'ZIP'),
    'code':    ('#607D8B', '#FFFFFF', 'COD'),
    'default': ('#90A4AE', '#FFFFFF', 'FIL'),
}

# Minimal 1×1 grey JPEG used only when Pillow is absent
_FALLBACK_JPEG = (
    b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
    b'\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c'
    b'\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c'
    b'\x1c $.\' ",#\x1c\x1c(7),01444\x1f\'9=82<.342\x1eC\t\t\t\x0c\x0b\x0c\x18'
    b'\r\r\x181\x1a\x1c\x1a1111111111111111111111111111111111111111111111111111'
    b'1111\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f'
    b'\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00'
    b'\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00'
    b'?\x00\xfb\xd4P\x00\x00\x00\x1f\xff\xd9'
)


# ===========================================================================
# Category helpers
# ===========================================================================

def _category(ext: str) -> str:
    if ext in IMAGE_EXTENSIONS:    return 'image'
    if ext in VIDEO_EXTENSIONS:    return 'video'
    if ext in AUDIO_EXTENSIONS:    return 'audio'
    if ext == 'pdf':                return 'pdf'
    if ext in DOC_EXTENSIONS:      return 'doc'
    if ext in SHEET_EXTENSIONS:    return 'sheet'
    if ext in SLIDE_EXTENSIONS:    return 'slide'
    if ext in ARCHIVE_EXTENSIONS:  return 'archive'
    if ext in CODE_EXTENSIONS:     return 'code'
    return 'default'


def _hex_to_rgb(h: str) -> tuple:
    h = h.lstrip('#')
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))


# ===========================================================================
# Thumbnail generation
# ===========================================================================

def _thumb_cache_path(file_path: str) -> str:
    digest = hashlib.md5(file_path.encode('utf-8')).hexdigest()
    return str(Path(THUMBNAIL_DIR) / f"{digest}.jpg")


def _placeholder_jpeg(ext: str) -> bytes:
    """Coloured 200×200 JPEG with a centred type label. Falls back to 1×1 if Pillow absent."""
    if not _PIL_AVAILABLE:
        return _FALLBACK_JPEG

    cat = _category(ext)
    bg_hex, fg_hex, label = _PALETTE.get(cat, _PALETTE['default'])
    bg = _hex_to_rgb(bg_hex)
    fg = _hex_to_rgb(fg_hex)

    img  = Image.new('RGB', THUMBNAIL_SIZE, bg)
    draw = ImageDraw.Draw(img)

    # Large centred label
    for font_path in (
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
        '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
        '/System/Library/Fonts/Helvetica.ttc',
        'C:\\Windows\\Fonts\\arialbd.ttf',
    ):
        try:
            big_font = ImageFont.truetype(font_path, 52)
            small_font = ImageFont.truetype(font_path, 20)
            break
        except Exception:
            continue
    else:
        big_font = small_font = ImageFont.load_default()

    bb  = draw.textbbox((0, 0), label, font=big_font)
    tw, th = bb[2]-bb[0], bb[3]-bb[1]
    draw.text(((THUMBNAIL_SIZE[0]-tw)//2, (THUMBNAIL_SIZE[1]-th)//2 - 10), label, fill=fg, font=big_font)

    ext_label = f'.{ext.upper()}' if ext else ''
    sb  = draw.textbbox((0, 0), ext_label, font=small_font)
    sw  = sb[2]-sb[0]
    draw.text(((THUMBNAIL_SIZE[0]-sw)//2, THUMBNAIL_SIZE[1]-34), ext_label, fill=fg, font=small_font)

    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=85)
    return buf.getvalue()


def _gen_image_thumb(src: str, dst: str) -> bool:
    """Resize an image to 200×200 JPEG. Requires Pillow."""
    if not _PIL_AVAILABLE:
        return False
    try:
        with Image.open(src) as img:
            if img.mode in ('RGBA', 'LA', 'P'):
                bg = Image.new('RGB', img.size, (255, 255, 255))
                converted = img.convert('RGBA') if img.mode == 'P' else img
                mask = converted.split()[-1] if converted.mode == 'RGBA' else None
                bg.paste(converted, mask=mask)
                img = bg
            elif img.mode != 'RGB':
                img = img.convert('RGB')

            img.thumbnail(THUMBNAIL_SIZE, Image.LANCZOS)
            canvas = Image.new('RGB', THUMBNAIL_SIZE, (255, 255, 255))
            offset = ((THUMBNAIL_SIZE[0]-img.width)//2, (THUMBNAIL_SIZE[1]-img.height)//2)
            canvas.paste(img, offset)
            canvas.save(dst, 'JPEG', quality=85)
        return True
    except Exception as e:
        logger.warning(f"Image thumb failed ({src}): {e}")
        return False


def _gen_video_thumb(src: str, dst: str) -> bool:
    """Extract a frame from a video as a 200×200 JPEG. Requires ffmpeg-python."""
    if not _FFMPEG_AVAILABLE or not _PIL_AVAILABLE:
        return False
    try:
        (
            ffmpeg
            .input(src, ss=1)
            .output(
                dst,
                vframes=1,
                format='image2',
                vcodec='mjpeg',
                vf=(
                    f'scale={THUMBNAIL_SIZE[0]}:{THUMBNAIL_SIZE[1]}'
                    ':force_original_aspect_ratio=decrease,'
                    f'pad={THUMBNAIL_SIZE[0]}:{THUMBNAIL_SIZE[1]}'
                    ':(ow-iw)/2:(oh-ih)/2:white'
                ),
            )
            .overwrite_output()
            .run(quiet=True)
        )
        return Path(dst).exists()
    except Exception as e:
        logger.warning(f"Video thumb failed ({src}): {e}")
        return False


def _get_thumbnail_bytes(file_path: str, ext: str) -> bytes:
    """
    Return JPEG bytes for *file_path*.
    Order: disk cache → generate real thumb → placeholder.
    Always succeeds.
    """
    cache = _thumb_cache_path(file_path)

    # 1. Serve from cache
    if Path(cache).exists():
        try:
            return Path(cache).read_bytes()
        except Exception:
            pass

    # 2. Try to generate a real thumbnail
    ok = False
    if ext in IMAGE_EXTENSIONS:
        ok = _gen_image_thumb(file_path, cache)
    elif ext in VIDEO_EXTENSIONS:
        ok = _gen_video_thumb(file_path, cache)

    if ok and Path(cache).exists():
        try:
            return Path(cache).read_bytes()
        except Exception:
            pass

    # 3. Placeholder
    data = _placeholder_jpeg(ext)
    try:
        Path(cache).write_bytes(data)   # cache the placeholder too
    except Exception:
        pass
    return data


def _thumb_url(file_path: str) -> str:
    """Build the URL the Flutter client will call for any file's thumbnail."""
    encoded = base64.urlsafe_b64encode(file_path.encode('utf-8')).decode()
    return f"/pc-transfer/thumbnail?path={encoded}"


# ===========================================================================
# Generic helpers
# ===========================================================================

def ensure_upload_directory(directory: str = DEFAULT_UPLOAD_DIR) -> None:
    Path(directory).mkdir(parents=True, exist_ok=True)


def is_allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def format_file_size(size_bytes: int) -> str:
    for unit, div in (('GB', 1024**3), ('MB', 1024**2), ('KB', 1024)):
        if size_bytes >= div:
            return f'{size_bytes/div:.1f} {unit}'
    return f'{size_bytes} B'


def get_file_size_mb(path) -> float:
    try:
        return Path(path).stat().st_size / (1024 * 1024)
    except OSError:
        return 0.0


def get_disk_space(directory: str) -> 'dict | None':
    try:
        if hasattr(os, 'statvfs'):
            s = os.statvfs(directory)
            total = s.f_frsize * s.f_blocks
            free  = s.f_frsize * s.f_bavail
        else:
            total, _, free = shutil.disk_usage(directory)
        used = total - free
        return {
            'total_bytes':   total,
            'used_bytes':    used,
            'free_bytes':    free,
            'total_gb':      round(total / 1024**3, 2),
            'used_gb':       round(used  / 1024**3, 2),
            'free_gb':       round(free  / 1024**3, 2),
            'usage_percent': round(used / total * 100, 1) if total else 0,
        }
    except Exception as e:
        logger.error(f'Disk space error ({directory}): {e}')
        return None


def is_safe_path(path_str: str) -> bool:
    try:
        return Path(path_str).exists()
    except Exception:
        return False


def get_available_drives() -> 'list[dict]':
    drives = []
    if os.name == 'nt':
        for letter in string.ascii_uppercase:
            dp = f'{letter}:\\'
            if Path(dp).exists():
                info = get_disk_space(dp) or {}
                drives.append({'name': f'Drive {letter}:', 'path': dp,
                                'total_gb': info.get('total_gb'),
                                'free_gb':  info.get('free_gb'),
                                'usage_percent': info.get('usage_percent')})
    else:
        mps = ['/']
        try:
            with open('/proc/mounts') as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].startswith('/') and parts[1] not in mps:
                        if Path(parts[1]).exists():
                            mps.append(parts[1])
        except FileNotFoundError:
            pass
        for mp in mps:
            info = get_disk_space(mp) or {}
            drives.append({'name': mp, 'path': mp,
                           'total_gb': info.get('total_gb'),
                           'free_gb':  info.get('free_gb'),
                           'usage_percent': info.get('usage_percent')})
    return drives


def _file_entry(item: Path) -> dict:
    """
    Build the complete file metadata dict used everywhere.
    Always includes `thumbnailUrl` – even for non-visual file types.
    """
    stat = item.stat()
    ext  = item.suffix.lower().lstrip('.')
    return {
        'name':          item.name,
        'path':          str(item),
        'type':          'file',
        'size':          stat.st_size,
        'sizeFormatted': format_file_size(stat.st_size),
        'extension':     ext,
        'category':      _category(ext),           # 'image' | 'video' | 'audio' | …
        'downloadable':  (ext in ALLOWED_DOWNLOAD_EXTENSIONS
                          and get_file_size_mb(item) <= MAX_DOWNLOAD_FILE_SIZE_MB),
        'modified':      datetime.fromtimestamp(stat.st_mtime).isoformat(),
        'mimeType':      mimetypes.guess_type(str(item))[0] or 'application/octet-stream',
        'thumbnailUrl':  _thumb_url(str(item)),    # ← always present
    }


# ===========================================================================
# ── Thumbnail endpoint ─────────────────────────────────────────────────────
# ===========================================================================

@pc_transfer_bp.route('/pc-transfer/thumbnail', methods=['GET'])
def serve_thumbnail():
    """
    GET /pc-transfer/thumbnail?path=<base64url-encoded-absolute-path>

    Always returns HTTP 200 with a 200×200 JPEG – the Flutter client
    never needs to handle a missing-image fallback.

    Cache-Control: 24 h – thumbnails are stable unless the file changes.
    """
    encoded = request.args.get('path', '')
    if not encoded:
        return Response(_placeholder_jpeg('default'), mimetype='image/jpeg')

    try:
        file_path = base64.urlsafe_b64decode(encoded.encode()).decode('utf-8')
    except Exception:
        return Response(_placeholder_jpeg('default'), mimetype='image/jpeg')

    if not is_safe_path(file_path):
        # Return a placeholder instead of 404 so the UI always shows something
        ext = Path(file_path).suffix.lower().lstrip('.')
        return Response(_placeholder_jpeg(ext), mimetype='image/jpeg')

    ext   = Path(file_path).suffix.lower().lstrip('.')
    data  = _get_thumbnail_bytes(file_path, ext)
    return Response(data, mimetype='image/jpeg',
                    headers={'Cache-Control': 'public, max-age=86400'})


# ===========================================================================
# ── Status ────────────────────────────────────────────────────────────────
# ===========================================================================

@transfer_bp.route('/file-transfer/status', methods=['GET'])
def get_transfer_status():
    try:
        return jsonify({
            'status':              'active',
            'version':             '2.1-thumbnails',
            'features':            ['upload', 'download', 'directory_management',
                                    'disk_space', 'file_validation',
                                    'multi_drive_support', 'universal_thumbnails'],
            'allowedExtensions':   list(ALLOWED_EXTENSIONS),
            'defaultDirectory':    DEFAULT_UPLOAD_DIR,
            'maxFileSize':         f"{MAX_FILE_SIZE_BYTES // (1024*1024)}MB",
            'thumbnailsAvailable': True,
            'pillowAvailable':     _PIL_AVAILABLE,
            'ffmpegAvailable':     _FFMPEG_AVAILABLE,
        })
    except Exception as e:
        logger.error(f'Status error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


# ===========================================================================
# ── PC-to-Phone routes ────────────────────────────────────────────────────
# ===========================================================================

@pc_transfer_bp.route('/pc-transfer/drives', methods=['GET'])
def get_drives():
    try:
        drives = get_available_drives()
        return jsonify({'status': 'success', 'drives': drives,
                        'total_drives': len(drives),
                        'os_type': 'windows' if os.name == 'nt' else 'unix'})
    except Exception as e:
        logger.error(f'Drives error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/browse', methods=['GET'])
def browse_directories():
    """
    Browse a directory.
    Every file entry always includes `thumbnailUrl`.
    Empty path → drive list.
    """
    try:
        path = request.args.get('path', '')

        if not path:
            return jsonify({
                'status': 'success', 'currentPath': '', 'parentPath': None,
                'drives': get_available_drives(), 'directories': [], 'files': [],
                'totalDirectories': 0, 'totalFiles': 0, 'isRoot': True,
            })

        if not is_safe_path(path):
            return jsonify({'status': 'error', 'error': 'Path not found'}), 404

        target = Path(path)
        if not target.is_dir():
            return jsonify({'status': 'error', 'error': 'Not a directory'}), 400

        directories, files = [], []
        try:
            for item in target.iterdir():
                try:
                    if item.is_dir():
                        directories.append({
                            'name': item.name, 'path': str(item), 'type': 'directory',
                            'modified': datetime.fromtimestamp(item.stat().st_mtime).isoformat(),
                        })
                    elif item.is_file():
                        files.append(_file_entry(item))
                except (OSError, PermissionError):
                    continue
        except PermissionError:
            return jsonify({'status': 'error', 'error': 'Permission denied'}), 403

        directories.sort(key=lambda x: x['name'].lower())
        files.sort(key=lambda x: x['name'].lower())

        if os.name == 'nt':
            parent = '' if len(str(target)) <= 3 else str(target.parent)
        else:
            parent = '' if str(target) == '/' else str(target.parent)

        return jsonify({
            'status': 'success', 'currentPath': str(target),
            'parentPath': parent, 'directories': directories, 'files': files,
            'totalDirectories': len(directories), 'totalFiles': len(files),
            'isRoot': False,
        })
    except Exception as e:
        logger.error(f'Browse error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/file-info', methods=['POST'])
def get_file_info():
    try:
        data = request.get_json()
        if not data:
            return jsonify({'status': 'error', 'error': 'No JSON data'}), 400
        file_paths = data.get('paths', [])
        if not file_paths:
            return jsonify({'status': 'error', 'error': 'No paths'}), 400
        if len(file_paths) > MAX_FILES_PER_REQUEST:
            return jsonify({'status': 'error', 'error': f'Max {MAX_FILES_PER_REQUEST} files'}), 400

        entries, total_size, dl_count = [], 0, 0
        for fp in file_paths:
            try:
                if not is_safe_path(fp):
                    continue
                p = Path(fp)
                if not p.is_file():
                    continue
                entry = _file_entry(p)
                if entry['downloadable']:
                    dl_count  += 1
                    total_size += entry['size']
                entries.append(entry)
            except (OSError, PermissionError) as e:
                logger.warning(f'Cannot access {fp}: {e}')

        return jsonify({
            'status': 'success', 'files': entries,
            'summary': {
                'totalFiles':         len(entries),
                'downloadableFiles':  dl_count,
                'totalSize':          total_size,
                'totalSizeFormatted': format_file_size(total_size),
                'maxFileSizeMb':      MAX_DOWNLOAD_FILE_SIZE_MB,
                'allowedExtensions':  list(ALLOWED_DOWNLOAD_EXTENSIONS),
            },
        })
    except Exception as e:
        logger.error(f'File-info error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/download', methods=['POST'])
def download_files():
    try:
        data = request.get_json()
        if not data:
            return jsonify({'status': 'error', 'error': 'No JSON data'}), 400
        file_paths = data.get('paths', [])
        if not file_paths:
            return jsonify({'status': 'error', 'error': 'No paths'}), 400

        info = []
        for fp in file_paths:
            try:
                if not is_safe_path(fp):
                    info.append({'path': fp, 'status': 'error', 'error': 'Access denied'})
                    continue
                p   = Path(fp)
                ext = p.suffix.lower().lstrip('.')
                if not p.is_file():
                    info.append({'path': fp, 'status': 'error', 'error': 'File not found'})
                    continue
                if ext not in ALLOWED_DOWNLOAD_EXTENSIONS:
                    info.append({'path': fp, 'status': 'error', 'error': f'Type .{ext} not allowed'})
                    continue
                smb = get_file_size_mb(p)
                if smb > MAX_DOWNLOAD_FILE_SIZE_MB:
                    info.append({'path': fp, 'status': 'error', 'error': f'File too large ({smb:.1f} MB)'})
                    continue
                enc  = base64.urlsafe_b64encode(fp.encode()).decode()
                stat = p.stat()
                info.append({
                    'path':          fp,
                    'name':          p.name,
                    'status':        'ready',
                    'download_url':  f'/pc-transfer/download-file/{enc}',
                    'thumbnail_url': _thumb_url(fp),
                    'size':          stat.st_size,
                    'size_formatted':format_file_size(stat.st_size),
                    'mime_type':     mimetypes.guess_type(str(p))[0] or 'application/octet-stream',
                })
            except Exception as e:
                logger.error(f'Prepare download error {fp}: {e}')
                info.append({'path': fp, 'status': 'error', 'error': str(e)})

        ok = [d for d in info if d.get('status') == 'ready']
        return jsonify({
            'status': 'success' if ok else 'partial', 'downloads': info,
            'summary': {'total_requested': len(file_paths),
                        'ready_for_download': len(ok),
                        'errors': len(info) - len(ok)},
        })
    except Exception as e:
        logger.error(f'Download-prepare error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/download-file/<encoded_path>', methods=['GET'])
def download_file(encoded_path):
    try:
        try:
            file_path = base64.urlsafe_b64decode(encoded_path.encode()).decode()
        except Exception:
            return jsonify({'error': 'Invalid encoded path'}), 400

        if not is_safe_path(file_path):
            return jsonify({'error': 'Access denied'}), 403

        p   = Path(file_path)
        ext = p.suffix.lower().lstrip('.')

        if not p.is_file():
            return jsonify({'error': 'File not found'}), 404
        if ext not in ALLOWED_DOWNLOAD_EXTENSIONS:
            return jsonify({'error': 'File type not allowed'}), 403
        if get_file_size_mb(p) > MAX_DOWNLOAD_FILE_SIZE_MB:
            return jsonify({'error': 'File too large'}), 413

        mime = mimetypes.guess_type(str(p))[0] or 'application/octet-stream'
        return send_file(str(p), as_attachment=True, download_name=p.name, mimetype=mime)
    except Exception as e:
        logger.error(f'Download error: {e}')
        return jsonify({'error': str(e)}), 500


@pc_transfer_bp.route('/pc-transfer/quick-access', methods=['GET'])
def get_quick_access_folders():
    try:
        home = Path.home()
        folders = []

        for drive in get_available_drives():
            folders.append({
                'name': drive['name'], 'path': drive['path'], 'type': 'drive',
                'file_count': 0, 'dir_count': 0, 'accessible': True,
                'storage_info': {k: drive.get(k) for k in ('total_gb', 'free_gb', 'usage_percent')},
            })

        for name, p in [
            ('Home',      home),
            ('Desktop',   home/'Desktop'),
            ('Documents', home/'Documents'),
            ('Downloads', home/'Downloads'),
            ('Pictures',  home/'Pictures'),
            ('Videos',    home/'Videos'),
            ('Music',     home/'Music'),
        ]:
            if p.exists() and p.is_dir():
                try:
                    items = list(p.iterdir())
                    fc, dc, acc = sum(1 for i in items if i.is_file()), sum(1 for i in items if i.is_dir()), True
                except PermissionError:
                    fc, dc, acc = 0, 0, False
                folders.append({'name': name, 'path': str(p), 'type': 'folder',
                                'file_count': fc, 'dir_count': dc, 'accessible': acc})

        return jsonify({'status': 'success', 'folders': folders, 'home_path': str(home),
                        'drives_count': sum(1 for f in folders if f['type'] == 'drive')})
    except Exception as e:
        logger.error(f'Quick-access error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


# ===========================================================================
# ── Phone-to-PC Upload routes ─────────────────────────────────────────────
# ===========================================================================

@transfer_bp.route('/file-transfer/directories', methods=['GET'])
def get_directories():
    try:
        home = Path.home()
        dirs = []
        ensure_upload_directory()
        dirs.append({'name': 'Phone Uploads', 'path': DEFAULT_UPLOAD_DIR, 'exists': True, 'writable': True})

        for name, dp in [
            ('Downloads', home/'Downloads'), ('Documents', home/'Documents'),
            ('Pictures',  home/'Pictures'),  ('Videos',    home/'Videos'),
            ('Music',     home/'Music'),     ('Desktop',   home/'Desktop'),
        ]:
            if dp.exists() and dp.is_dir():
                try:
                    t = dp/'.write_test'; t.touch(); t.unlink(); w = True
                except (PermissionError, OSError):
                    w = False
                dirs.append({'name': name, 'path': str(dp), 'exists': True, 'writable': w})

        return jsonify({'status': 'success', 'directories': dirs, 'homeDirectory': str(home)})
    except Exception as e:
        logger.error(f'Directories error: {e}')
        return jsonify({'status': 'error', 'error': str(e), 'directories': [], 'homeDirectory': str(Path.home())}), 500


@transfer_bp.route('/file-transfer/upload', methods=['POST'])
def upload_files():
    try:
        if 'files' not in request.files:
            return jsonify({'status': 'error', 'error': 'No files field'}), 400

        files    = request.files.getlist('files')
        dest     = request.form.get('target_directory', DEFAULT_UPLOAD_DIR)
        ensure_upload_directory(dest)
        dest_p   = Path(dest)

        uploaded, skipped, errors = [], [], []
        for f in files:
            if not f.filename:
                continue
            try:
                if not is_allowed_file(f.filename):
                    skipped.append({'filename': f.filename, 'reason': 'File type not allowed'})
                    continue
                name = secure_filename(f.filename) or f'upload_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
                fp   = dest_p / name
                stem, suf, n = Path(name).stem, Path(name).suffix, 1
                while fp.exists():
                    fp = dest_p / f'{stem}_{n}{suf}'; n += 1
                f.save(str(fp))
                sz = fp.stat().st_size
                uploaded.append({'originalName': f.filename, 'savedName': fp.name,
                                  'path': str(fp), 'size': sz, 'sizeFormatted': format_file_size(sz)})
                logger.info(f'Uploaded: {fp.name} ({sz} bytes)')
            except Exception as e:
                logger.error(f'Upload error {f.filename}: {e}')
                errors.append(str(e))

        if uploaded:
            status, msg = 'success', f'Uploaded {len(uploaded)} file(s)'
        elif skipped:
            status, msg = 'partial', f'{len(skipped)} file(s) skipped'
        else:
            status, msg = 'error', 'No files uploaded'

        resp = {'status': status, 'message': msg, 'uploadedFiles': uploaded,
                'skippedFiles': skipped, 'targetDirectory': dest,
                'totalUploaded': len(uploaded), 'totalSkipped': len(skipped)}
        if errors:
            resp['errors'] = errors
        return jsonify(resp)
    except Exception as e:
        logger.error(f'Upload endpoint error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@transfer_bp.route('/file-transfer/create-directory', methods=['POST'])
def create_directory():
    try:
        data = request.get_json()
        if not data or data.get('action') != 'create_directory':
            return jsonify({'status': 'error', 'error': 'Invalid request'}), 400
        path_str = data.get('data', {}).get('path', '')
        if not path_str:
            return jsonify({'status': 'error', 'error': 'No path provided'}), 400
        target = Path(path_str)
        try:
            target.resolve().relative_to(Path.home().resolve())
        except ValueError:
            return jsonify({'status': 'error', 'error': 'Must be within home directory'}), 403
        target.mkdir(parents=True, exist_ok=True)
        return jsonify({'status': 'success', 'message': f'Created: {path_str}'})
    except Exception as e:
        logger.error(f'Create-dir error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500


@transfer_bp.route('/file-transfer/disk-space', methods=['GET'])
def get_disk_space_info():
    try:
        directory = request.args.get('directory', DEFAULT_UPLOAD_DIR)
        dp = Path(directory)
        if not dp.exists():
            dp = Path(DEFAULT_UPLOAD_DIR)
            ensure_upload_directory()
        info = get_disk_space(str(dp))
        if info is None:
            return jsonify({'status': 'error', 'error': 'Could not read disk space'}), 500
        return jsonify({'status': 'success', 'directory': str(dp), **info})
    except Exception as e:
        logger.error(f'Disk-space error: {e}')
        return jsonify({'status': 'error', 'error': str(e)}), 500
