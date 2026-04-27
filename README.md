# PC Mouse & Keyboard Control Server

A Flask-based HTTP server that exposes REST API endpoints to remotely control a PC's mouse, keyboard, and gestures from a mobile app (e.g. Flutter). The server runs on the PC and listens for JSON commands sent over the local network.

---

## Project Structure

```
project-root/
├── main.py                        # App entry point — creates Flask app, registers blueprints, starts server
├── requirements.txt               # Python dependencies
├── config/
│   └── settings.py                # Centralized config (host, port, cooldowns, sensitivity limits)
├── controllers/
│   ├── __init__.py
│   ├── mouse_controller.py        # Wraps pynput mouse.Controller — move, click, scroll, drag
│   └── keyboard_controller.py     # Wraps pynput keyboard.Controller — type, key press, shortcuts, zoom
├── models/
│   ├── __init__.py
│   └── gesture_state.py           # Stateful gesture tracking (drag, text-selection, scroll/zoom cooldowns)
├── routes/
│   ├── __init__.py
│   ├── mouse_routes.py            # Blueprint: POST /mouse
│   ├── keyboard_routes.py         # Blueprint: POST /keyboard
│   ├── gesture_routes.py          # Blueprint: POST /gesture
│   ├── status_routes.py           # Blueprint: GET /ping, GET /status, POST /reset
│   └── file_transfer_routes.py    # Blueprints: phone→PC upload, PC→phone download, thumbnails
└── utils/
    ├── __init__.py
    ├── key_mapper.py              # Converts string key names to pynput Key/KeyCode objects
    ├── logger.py                  # Configures root logger (INFO level, timestamped)
    └── network_utils.py           # Local IP detection, startup banner printer
```

---

## Dependencies

```
flask==2.3.3
pynput==1.7.6
Pillow==10.4.0
ffmpeg-python==0.2.0
werkzeug==2.3.7
```

Install: `pip install -r requirements.txt`

**Optional runtime dependencies (degrade gracefully if absent):**
- **Pillow** — required for real image/video thumbnails; falls back to colored JPEG placeholders
- **ffmpeg-python** — required for video frame thumbnails; falls back to placeholder

---

## Running the Server

```bash
python main.py
```

Server binds to `0.0.0.0:8080` by default. The startup banner prints the local IP and connection instructions. Both the PC and mobile device must be on the same local network.

Config can be changed in `config/settings.py`:

| Setting | Default | Description |
|---|---|---|
| `HOST` | `0.0.0.0` | Bind address |
| `PORT` | `8080` | Listen port |
| `DEBUG` | `False` | Flask debug mode |
| `SCROLL_COOLDOWN` | `0.05s` | Min time between scroll events |
| `ZOOM_COOLDOWN` | `0.1s` | Min time between zoom events |
| `SCROLL_SENSITIVITY` | `0.5` | Gesture scroll multiplier |
| `ZOOM_SENSITIVITY` | `0.3` | Gesture zoom multiplier |
| `MAX_SCROLL_AMOUNT` | `5` | Max scroll ticks per event |
| `MAX_ZOOM_AMOUNT` | `3` | Max zoom steps per event |
| `KEY_PRESS_DELAY` | `0.01s` | Delay between individual key presses |
| `KEY_COMBINATION_DELAY` | `0.05s` | Hold duration for key combos |

---

## API Reference

All request and response bodies are JSON. All endpoints return `{"status": "success"|"error", ...}`.

### Mouse — `POST /mouse`

**Body shape:** `{ "action": "<action>", "data": { ... } }`

| `action` | `data` fields | Description |
|---|---|---|
| `move` | `dx`, `dy` (float) | Move cursor by delta pixels |
| `left_click` | — | Single left click |
| `right_click` | — | Single right click |
| `double_click` | — | Double left click |
| `middle_click` | — | Middle button click |
| `scroll_up` | `amount` (int, default 1) | Scroll up N ticks |
| `scroll_down` | `amount` (int, default 1) | Scroll down N ticks |
| `smooth_scroll` | `direction` (`up`/`down`), `intensity` (float) | Intensity-scaled scroll, clamped to 1–5 ticks |
| `pinch_zoom` | `scale_delta` (float) | Ctrl+Scroll zoom; positive = zoom in |
| `drag_start` | `finger_count` (int), `selection_mode` (bool) | Press left button; only acts on `finger_count == 1` |
| `drag_update` | `dx`, `dy` (float) | Move mouse while button held |
| `drag_end` | — | Release left button, reset drag state |
| `scroll_horizontal` | `direction` (`left`/`right`), `amount` (int) | Horizontal scroll; falls back to arrow keys if unsupported |

---

### Keyboard — `POST /keyboard`

**Body shape:** `{ "action": "<action>", "data": { ... } }`

| `action` | `data` fields | Description |
|---|---|---|
| `type` | `text` (string) | Type a string of text |
| `key` | `key` (string), `shift`/`ctrl`/`alt`/`cmd` (bool) | Press a key with optional modifiers |
| `key_press` | `key` (string) | Legacy: press a key with no modifiers |
| `key_combination` | `keys` (string[]) | Press all keys simultaneously |
| `key_hold_start` | `key` (string) | Hold a key down |
| `key_hold_end` | `key` (string) | Release a held key |
| `enhanced_shortcut` | `type` (string) | Execute a named shortcut (see table below) |

**Supported shortcut names** (`enhanced_shortcut`):

`select_all`, `copy`, `paste`, `cut`, `undo`, `redo`, `find`, `replace`, `save`, `new`, `open`, `print`, `zoom_in`, `zoom_out`, `zoom_reset`, `refresh`, `home`, `end`

**Key name strings** (accepted by all key actions):

Standard names: `enter`, `space`, `backspace`, `delete`, `tab`, `escape`, `shift`, `ctrl`, `alt`, `cmd`, `up`, `down`, `left`, `right`, `home`, `end`, `page_up`, `page_down`, `caps_lock`, `insert`, `print_screen`, `pause`, `menu`, `f1`–`f12`, `num_0`–`num_9`, `+`, `-`, `*`, `/`, `=`, `0`

Flutter arrow format also accepted: `up_arrow`, `down_arrow`, `left_arrow`, `right_arrow`

Single characters (e.g. `"a"`, `"Z"`, `"5"`) are passed directly via `KeyCode.from_char()`.

---

### Gestures — `POST /gesture`

**Body shape:** `{ "type": "<gesture_type>", "data": { ... } }`

| `type` | `data` fields | Description |
|---|---|---|
| `two_finger_scroll` | `deltaY` (float), `sensitivity` (float, default 0.5) | Scroll based on finger movement delta |
| `pinch_zoom` | `scaleDelta` (float), `sensitivity` (float, default 0.3) | Zoom based on pinch scale change |
| `text_selection` | `phase` (`start`/`update`/`end`), `finger_count` (int), `dx`/`dy` (float, on update) | Drag-select text; only works with `finger_count == 1` |
| `three_finger_swipe` | `direction` (`up`/`down`/`left`/`right`) | Desktop navigation shortcuts |

**Three-finger swipe key mappings:**

| Direction | Keys sent |
|---|---|
| `up` | `cmd+f3` (Mission Control / Task View) |
| `down` | `cmd+f11` (Show Desktop) |
| `left` | `ctrl+alt+right` (Next virtual desktop) |
| `right` | `ctrl+alt+left` (Previous virtual desktop) |

---

### Status & Control

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/ping` | Health check; returns `{"status": "ok"}` |
| `GET` | `/status` | Mouse position, server IP, active features, gesture state, config values |
| `POST` | `/reset` | Releases all held keys and mouse buttons; resets gesture state |

---

### File Transfer

#### Phone → PC Upload

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/file-transfer/status` | Server info, feature flags, Pillow/ffmpeg availability |
| `GET` | `/file-transfer/directories` | List writable directories (Downloads, Documents, etc.) |
| `POST` | `/file-transfer/upload` | Multipart upload; `files` field + optional `target_directory` form field |
| `POST` | `/file-transfer/create-directory` | Create a directory under home; body: `{"action": "create_directory", "data": {"path": "..."}}` |
| `GET` | `/file-transfer/disk-space` | Disk usage for a given `?directory=` path |

**Upload constraints:** Max 500 MB per request, file type must be in `ALLOWED_EXTENSIONS`. Duplicate filenames are auto-renamed (`file_1.ext`, `file_2.ext`, ...).

#### PC → Phone Download

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/pc-transfer/drives` | List available drives/mount points with disk usage |
| `GET` | `/pc-transfer/browse?path=<path>` | List directory contents; empty path returns drives |
| `POST` | `/pc-transfer/file-info` | Get metadata + download URLs for a list of paths; body: `{"paths": [...]}` |
| `POST` | `/pc-transfer/download` | Prepare download URLs for a list of paths |
| `GET` | `/pc-transfer/download-file/<encoded_path>` | Stream a file; `encoded_path` is base64url-encoded absolute path |
| `GET` | `/pc-transfer/thumbnail?path=<encoded_path>` | Always returns 200×200 JPEG (real preview or colored placeholder) |
| `GET` | `/pc-transfer/quick-access` | Common folders (Desktop, Documents, Downloads, etc.) with file counts |

**Download constraints:** Max 1 GB per file, file type must be in `ALLOWED_DOWNLOAD_EXTENSIONS`. All paths are base64url-encoded in URLs.

**Thumbnail behavior:**
1. Checks disk cache (`~/.../PhoneUploads/.thumbnails/<md5_hash>.jpg`)
2. For images: resizes with Pillow (requires Pillow)
3. For videos: extracts frame at t=1s with ffmpeg (requires both Pillow and ffmpeg-python)
4. Fallback: colored 200×200 JPEG with type label (e.g. `VID`, `PDF`, `ZIP`)
5. Guaranteed HTTP 200 — never 404

---

## Architecture Notes

### Global Instances
Each route module instantiates its own `MouseController`, `KeyboardController`, and `GestureState` at module level. These are **not shared across blueprints** — if cross-route state consistency is needed in future, these should be moved to a shared singleton or application context.

### Gesture State & Cooldowns
`GestureState` tracks:
- Whether a drag/text-selection is in progress (`is_dragging`, `is_text_selecting`, `drag_start_position`)
- Timestamps of last scroll and zoom events for cooldown enforcement (`can_scroll()`, `can_zoom()`)

Cooldowns prevent event flooding from high-frequency mobile input. Values are configurable in `Config`.

### Zoom Implementation
Zoom is implemented as `Ctrl + mouse scroll`. The `KeyboardController.zoom_with_ctrl()` method presses and holds Ctrl, then the caller sends scroll events, then `release_ctrl_for_zoom()` releases Ctrl. This pattern mirrors how browser/OS zoom works.

### Error Recovery
- All route handlers catch exceptions and return `{"status": "error", "error": "..."}` with HTTP 500.
- The `/mouse` endpoint calls `gesture_state.reset_drag()` and `keyboard_controller.release_all_keys()` on unhandled exceptions to prevent stuck input state.
- `release_all_keys()` attempts to release `ctrl`, `alt`, `shift`, and `cmd`; failures are silently ignored.

### File Path Security
- Upload paths are validated with `werkzeug.utils.secure_filename`.
- Directory creation is restricted to within `Path.home()` via `relative_to()` check.
- Download paths are validated with `Path(path).exists()` (`is_safe_path()`). Note: this does **not** restrict to a specific base directory — any existing path on the filesystem can be accessed.

---

## Key Files for Common Tasks

| Task | File(s) to edit |
|---|---|
| Add a new mouse action | `routes/mouse_routes.py` → `handle_mouse_command()` |
| Add a new keyboard shortcut | `controllers/keyboard_controller.py` → `self.shortcut_map` |
| Add a new key name mapping | `utils/key_mapper.py` → `special_keys` dict |
| Add a new gesture type | `routes/gesture_routes.py` → `handle_gesture_command()` |
| Change server port or sensitivity | `config/settings.py` |
| Add a new file transfer endpoint | `routes/file_transfer_routes.py` |
| Extend allowed upload file types | `routes/file_transfer_routes.py` → `ALLOWED_EXTENSIONS` set |
| Change thumbnail size | `routes/file_transfer_routes.py` → `THUMBNAIL_SIZE` constant |
