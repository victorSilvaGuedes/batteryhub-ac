import json
import mmap
import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PERSISTENT_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or BASE_DIR,
    "BatteryHub-AC",
)
CONFIG_PATHS = [
    os.path.join(BASE_DIR, "config.local.json"),
    os.path.join(PERSISTENT_DIR, "config.local.json"),
]
SETTINGS_PATH = os.path.join(PERSISTENT_DIR, "settings.ini")
LOCAL_SETTINGS_PATH = os.path.join(BASE_DIR, "settings.ini")
DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
DEFAULT_SETTINGS = {
    "ShowEnergy": "1",
    "ShowOutdoor": "1",
}
POLL_ONLINE_SEC = 10
POLL_OFFLINE_SEC = 15
MAX_PIXELS = 1_048_576
MMAP_SIZE = 4 << 20

DEFAULT_MODES = ["auto", "cool", "dry", "fan", "heat"]
DEFAULT_FANS = ["auto", "silent", "low", "medium", "high", "turbo"]
DEFAULT_GEARS = ["50", "75", "100"]
DEFAULT_SWINGS = ["off", "vertical", "horizontal", "both"]
TIMER_PRESETS = [("30", "30m"), ("60", "1h"), ("120", "2h"), ("240", "4h")]

I18N = {
    "en": {
        "title": "Air Conditioner",
        "on": "On",
        "off": "Off",
        "offline": "Offline",
        "self_clean": "Self-clean",
        "turn_on": "Turn on",
        "turn_off": "Turn off",
        "temp_down": "Decrease (-1°C)",
        "temp_up": "Increase (+1°C)",
        "open_dashboard": "Open dashboard",
        "indoor": "Indoor",
        "outdoor": "Outdoor",
        "mode": "Mode",
        "fan": "Fan speed",
        "power_limit": "Power limit",
        "swing": "Swing",
        "functions": "Functions",
        "timer": "Auto-off timer",
        "off_at": "Off at",
        "cancel": "Cancel",
        "usage": "Usage",
        "last_24h": "Last 24h",
        "backend_unavailable": "Local backend unavailable",
        "backend_hint": "Start your AC backend on port 8000.",
        "modes": {
            "auto": "Auto",
            "cool": "Cool",
            "dry": "Dry",
            "fan": "Fan",
            "heat": "Heat",
        },
        "fans": {
            "auto": "Auto",
            "silent": "Silent",
            "low": "Low",
            "medium": "Med",
            "high": "High",
            "turbo": "Turbo",
        },
        "swings": {
            "off": "Off",
            "vertical": "Vert",
            "horizontal": "Horiz",
            "both": "Both",
        },
        "funcs": [
            ("eco", "Eco"),
            ("turbo", "Turbo"),
            ("sleep", "Sleep"),
            ("breeze_away", "Breeze away"),
            ("purifier", "Purifier"),
            ("display_on", "LED"),
            ("beep", "Beep"),
            ("self_clean_active", "Self-clean"),
        ],
    },
    "pt": {
        "title": "Ar-condicionado",
        "on": "Ligado",
        "off": "Desligado",
        "offline": "Offline",
        "self_clean": "Limpeza",
        "turn_on": "Ligar",
        "turn_off": "Desligar",
        "temp_down": "Diminuir (-1°C)",
        "temp_up": "Aumentar (+1°C)",
        "open_dashboard": "Abrir painel",
        "indoor": "Interna",
        "outdoor": "Externa",
        "mode": "Modo",
        "fan": "Ventilação",
        "power_limit": "Limite de potência",
        "swing": "Oscilação",
        "functions": "Funções",
        "timer": "Desligar automaticamente",
        "off_at": "Desliga às",
        "cancel": "Cancelar",
        "usage": "Consumo",
        "last_24h": "Últimas 24h",
        "backend_unavailable": "Backend local indisponível",
        "backend_hint": "Inicie o servidor do ar-condicionado na porta 8000.",
        "modes": {
            "auto": "Auto",
            "cool": "Gelar",
            "dry": "Secar",
            "fan": "Vent.",
            "heat": "Aquec.",
        },
        "fans": {
            "auto": "Auto",
            "silent": "Silenc.",
            "low": "Baixa",
            "medium": "Média",
            "high": "Alta",
            "turbo": "Turbo",
        },
        "swings": {
            "off": "Desl.",
            "vertical": "Vert",
            "horizontal": "Horiz",
            "both": "Ambos",
        },
        "funcs": [
            ("eco", "Eco"),
            ("turbo", "Turbo"),
            ("sleep", "Dormir"),
            ("breeze_away", "Sem vento"),
            ("purifier", "Purificador"),
            ("display_on", "LED"),
            ("beep", "Bipe"),
            ("self_clean_active", "Limpeza"),
        ],
    },
}

state_lock = threading.Lock()
state = {
    "ac": None,
    "energy": None,
    "online": False,
    "error": None,
    "show_values": True,
    "settings": dict(DEFAULT_SETTINGS),
    "lang": "en",
    "look": 1,
    "area_actions": {},
}
memory_maps = {}
wake_event = threading.Event()


def resolve_lang(code):
    c = str(code or "").strip().lower()
    return "pt" if c.startswith("pt") else "en"


def tr(lang_key):
    return I18N.get(lang_key, I18N["en"])


def emit(obj):
    # ensure_ascii=True escapes ° as \u00b0 so Windows cp1252 pipes never corrupt UTF-8 JSON.
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def log(msg):
    emit({"log": str(msg)})


def load_config():
    cfg = {
        "backend_url": DEFAULT_BACKEND_URL,
        "api_token": "",
        "title": "",
    }
    for path in CONFIG_PATHS:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if data.get("backend_url"):
                    cfg["backend_url"] = str(data["backend_url"]).rstrip("/")
                if data.get("open_url"):
                    cfg["open_url"] = str(data["open_url"])
                if data.get("api_token"):
                    cfg["api_token"] = str(data["api_token"]).strip()
                if data.get("title"):
                    cfg["title"] = str(data["title"]).strip()
            break
        except Exception as exc:
            print(f"config error ({path}): {exc}", file=sys.stderr, flush=True)
    return cfg


def load_settings():
    cfg = dict(DEFAULT_SETTINGS)
    for path in (SETTINGS_PATH, LOCAL_SETTINGS_PATH):
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if "=" in line:
                        k, v = line.split("=", 1)
                        cfg[k.strip()] = v.strip()
            break
        except Exception as exc:
            print(f"settings read error ({path}): {exc}", file=sys.stderr, flush=True)
    return cfg


def save_settings(cfg):
    content = "".join(f"{k}={v}\n" for k, v in cfg.items())
    for path in (SETTINGS_PATH, LOCAL_SETTINGS_PATH):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        except Exception as exc:
            print(f"settings write error ({path}): {exc}", file=sys.stderr, flush=True)


def build_headers(api_token="", extra=None):
    headers = {"User-Agent": "BatteryHub-AC/1.0"}
    if api_token:
        headers["X-API-Token"] = api_token
    if extra:
        headers.update(extra)
    return headers


def http_get_json(url, api_token="", timeout=4):
    req = urllib.request.Request(url, headers=build_headers(api_token))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url, payload, api_token="", timeout=8):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers=build_headers(api_token, {"Content-Type": "application/json"}),
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def emit_reading(ac, online):
    if not online or not ac:
        emit({"readings": [{"widget": "ac", "text": "off", "label": "", "hot": False, "click": "open"}]})
        return
    if ac.get("power_on"):
        temp = ac.get("indoor_temp")
        if temp is None:
            temp = ac.get("target_temp")
        txt = f"{round(float(temp))}°" if temp is not None else "on"
        emit({"readings": [{"widget": "ac", "text": txt, "label": "", "hot": False, "click": "open"}]})
    else:
        emit({"readings": [{"widget": "ac", "text": "off", "label": "", "hot": False, "click": "open"}]})


def emit_menu(ac, online, lang_key=None):
    if lang_key is None:
        with state_lock:
            lang_key = state["lang"]
    t = tr(lang_key)
    items = []
    if online and ac:
        is_on = bool(ac.get("power_on"))
        items.append({
            "command": "toggle_power",
            "name": t["turn_off"] if is_on else t["turn_on"],
            "glyph": "E7E8",
            "on": is_on,
        })
        items.append({"command": "temp_down", "name": t["temp_down"], "glyph": "E738", "on": False})
        items.append({"command": "temp_up", "name": t["temp_up"], "glyph": "E710", "on": False})
    items.append({"command": "open", "name": t["open_dashboard"], "glyph": "E8A7", "on": False})
    emit({"menu": items})


def poll_loop():
    while True:
        cfg = load_config()
        base = cfg["backend_url"].rstrip("/")
        token = cfg.get("api_token", "")
        try:
            ac = http_get_json(f"{base}/api/ac/state", api_token=token, timeout=4)
            energy = None
            try:
                energy = http_get_json(f"{base}/api/energy/summary?range=24h", api_token=token, timeout=4)
            except Exception:
                pass
            with state_lock:
                state["ac"] = ac
                state["energy"] = energy
                state["online"] = True
                state["error"] = None
                state["look"] += 1
                lang_key = state["lang"]
            emit_reading(ac, True)
            emit_menu(ac, True, lang_key)
            emit({"redraw": True})
            wait_sec = POLL_ONLINE_SEC
        except Exception as exc:
            with state_lock:
                state["online"] = False
                state["error"] = str(exc)
                state["look"] += 1
                lang_key = state["lang"]
            emit_reading(None, False)
            emit_menu(None, False, lang_key)
            emit({"redraw": True})
            wait_sec = POLL_OFFLINE_SEC

        wake_event.wait(wait_sec)
        wake_event.clear()


def send_control(payload):
    cfg = load_config()
    base = cfg["backend_url"].rstrip("/")
    token = cfg.get("api_token", "")
    try:
        ac = http_post_json(f"{base}/api/ac/control", payload, api_token=token, timeout=8)
        with state_lock:
            state["ac"] = ac
            state["online"] = True
            state["error"] = None
            state["look"] += 1
            lang_key = state["lang"]
        emit_reading(ac, True)
        emit_menu(ac, True, lang_key)
        emit({"redraw": True})
    except Exception as exc:
        log(f"AC control failed: {exc}")


def open_dashboard():
    cfg = load_config()
    open_url = cfg.get("open_url") or cfg["backend_url"]
    try:
        webbrowser.open(open_url)
    except Exception as exc:
        log(f"Failed to open dashboard: {exc}")


def dispatch_action(action):
    if not action:
        return
    if action == "open":
        open_dashboard()
        return
    with state_lock:
        cur_ac = state["ac"]
    if not cur_ac:
        return
    if action == "toggle_power":
        payload = {"power_on": not bool(cur_ac.get("power_on"))}
    elif action == "temp_down":
        payload = {"target_temp": max(16.0, float(cur_ac.get("target_temp") or 24.0) - 1.0)}
    elif action == "temp_up":
        payload = {"target_temp": min(31.0, float(cur_ac.get("target_temp") or 24.0) + 1.0)}
    elif action.startswith("set_mode:"):
        payload = {"mode": action.split(":", 1)[1]}
    elif action.startswith("set_fan:"):
        payload = {"fan_speed": action.split(":", 1)[1]}
    elif action.startswith("set_gear:"):
        payload = {"rate_select": action.split(":", 1)[1]}
    elif action.startswith("set_swing:"):
        payload = {"swing": action.split(":", 1)[1]}
    elif action.startswith("set_timer:"):
        payload = {"sleep_timer_minutes": int(action.split(":", 1)[1])}
    elif action == "start_self_clean":
        if cur_ac.get("self_clean_active"):
            return
        payload = {"start_self_clean": True}
    elif action.startswith("toggle_flag:"):
        flag = action.split(":", 1)[1]
        payload = {flag: not bool(cur_ac.get(flag))}
    else:
        return
    threading.Thread(target=send_control, args=(payload,), daemon=True).start()


def font_load(size, bold=False):
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "C:\\Windows\\Fonts\\segoeuib.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "C:\\Windows\\Fonts\\segoeui.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, max(8, int(round(size))))
        except OSError:
            continue
    return ImageFont.load_default()


# Hallmark Option 1 — Obsidian Rail tokens (single palette block).
def parse_bgr_palette(colours_str, light):
    if light:
        pal = {
            "panel": (246, 243, 237),
            "surface": (235, 230, 221),
            "text": (22, 21, 19),
            "dim": (104, 98, 89),
            "stroke": (216, 209, 198),
            "accent": (2, 132, 199),
            "blue": (2, 132, 199),
            "red": (180, 35, 24),
            "track": (210, 204, 194),
            "power_on": (6, 118, 71),
            "on_power": (255, 255, 255),
            "on_accent": (255, 255, 255),
            "amber": (154, 91, 0),
        }
    else:
        pal = {
            "panel": (17, 18, 21),
            "surface": (27, 29, 35),
            "text": (244, 244, 245),
            "dim": (146, 151, 162),
            "stroke": (42, 45, 54),
            "accent": (56, 189, 248),
            "blue": (56, 189, 248),
            "red": (248, 113, 113),
            "track": (52, 56, 66),
            "power_on": (52, 211, 153),
            "on_power": (10, 20, 16),
            "on_accent": (10, 15, 22),
            "amber": (245, 185, 66),
        }

    parts = [p.strip() for p in str(colours_str or "").split(",") if p.strip()]
    keys = ["panel", "text", "dim", "stroke", "accent", "blue", "red", "track"]
    for i, key in enumerate(keys):
        if i >= len(parts):
            break
        raw = parts[i].lower().replace("0x", "")
        if len(raw) == 6:
            try:
                bgr = int(raw, 16)
                b = (bgr >> 16) & 0xFF
                g = (bgr >> 8) & 0xFF
                r = bgr & 0xFF
                pal[key] = (r, g, b)
            except ValueError:
                pass
    return pal


def make_ac_pixel_16(fg, n=16):
    # Exact replica of BatteryHub's official addons/components/src/icon.rs renderer:
    # 4x4 subpixel coverage sampling in (0..1, 0..1) with line = max(1.25 / n, 0.075).
    sub = 4
    line = max(1.25 / n, 0.075)

    def inside(x, y, x0, y0, x1, y1):
        return x0 <= x < x1 and y0 <= y < y1

    def frame(x, y, x0, y0, x1, y1):
        return inside(x, y, x0, y0, x1, y1) and not inside(x, y, x0 + line, y0 + line, x1 - line, y1 - line)

    def ink(x, y):
        body = frame(x, y, 0.02, 0.16, 0.98, 0.62)
        louver = inside(x, y, 0.16, 0.44, 0.84, 0.44 + line)
        led = inside(x, y, 0.74, 0.28, 0.84, 0.36)
        air = any(inside(x, y, px - line / 2.0, 0.70, px + line / 2.0, 0.88) for px in (0.26, 0.50, 0.74))
        return body or louver or led or air

    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    px = img.load()
    r, g, b = fg[0], fg[1], fg[2]
    for py in range(n):
        for pxx in range(n):
            hit = 0
            for sy in range(sub):
                y = (py + (sy + 0.5) / sub) / n
                for sx in range(sub):
                    x = (pxx + (sx + 0.5) / sub) / n
                    if ink(x, y):
                        hit += 1
            if hit:
                px[pxx, py] = (r, g, b, (hit * 255) // (sub * sub))
    return img


def render_taskbar_icon(h_px, scale, light, ac, online, mono=False):
    h = max(16, int(h_px) or int(round(36 * scale)))
    w = int(round(h * 1.0))
    pal = parse_bgr_palette("", light)
    if mono:
        fg = (255, 255, 255, 255)
    elif online and ac and ac.get("power_on"):
        fg = (*pal["accent"], 255)
    else:
        fg = (*pal["text"], 255)

    img = make_ac_pixel_16(fg, n=h)
    return img if w == h else img.resize((w, h), Image.Resampling.LANCZOS)


def fmt_temp(val, lang_key="en"):
    if val is None:
        return "—"
    s = f"{float(val):.1f}°C"
    return s.replace(".", ",") if lang_key == "pt" else s


def fmt_timer_label(ac, t):
    raw = ac.get("timer_off_at") if ac else None
    if not raw:
        return ""
    if isinstance(raw, str) and len(raw) <= 12 and ":" in raw and "T" not in raw:
        return f"{t['off_at']} {raw}"
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone()
        return f"{t['off_at']} {dt.strftime('%H:%M')}"
    except Exception:
        return ""


def blend_rgb(bg, fg, alpha):
    return (
        int(round(bg[0] * (1 - alpha) + fg[0] * alpha)),
        int(round(bg[1] * (1 - alpha) + fg[1] * alpha)),
        int(round(bg[2] * (1 - alpha) + fg[2] * alpha)),
        255,
    )


def draw_text_right(draw, x_right, y, text, font, fill):
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text((x_right - tw, y), text, font=font, fill=fill)


def draw_power_icon(draw, cx, cy, r, color, width):
    # Clean geometric power symbol: open arc at top + vertical bar
    bbox = [cx - r, cy - r, cx + r, cy + r]
    draw.arc(bbox, start=308, end=232, fill=color, width=width)
    draw.line([(cx, cy - r * 1.12), (cx, cy - r * 0.05)], fill=color, width=width)


def draw_text_center(draw, cx, cy, text, font, fill):
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), text, font=font, fill=fill)


def register_area(areas, buttons, x0, y0, x1, y1, ss, action):
    idx = len(areas)
    ox0 = int(round(x0 / ss))
    oy0 = int(round(y0 / ss))
    ow = max(1, int(round((x1 - x0) / ss)))
    oh = max(1, int(round((y1 - y0) / ss)))
    areas.append([ox0, oy0, ow, oh])
    buttons[idx] = action


def draw_segmented(draw, areas, buttons, x, y, w, h, items, active_key, action_prefix, pal, s, ss, f_ctrl, is_on=True):
    line_w = max(1, int(round(1 * s)))
    r = int(round(7 * s))
    surface = (*pal["surface"], 255)
    stroke = (*pal["stroke"], 255)
    accent = (*pal["blue"], 255)
    on_accent = (*pal["on_accent"], 255)
    dim = (*pal["dim"], 255)
    text = (*pal["text"], 255)

    draw.rounded_rectangle([x, y, x + w, y + h], radius=r, fill=surface, outline=stroke, width=line_w)
    if not items:
        return
    pad = int(round(3 * s))
    slot_w = (w - pad * 2) / len(items)
    for i, (key, label) in enumerate(items):
        x0 = x + pad + slot_w * i
        x1 = x0 + slot_w
        active = key == active_key
        if active:
            fill = accent if is_on else blend_rgb(pal["surface"], pal["text"], 0.14)
            draw.rounded_rectangle([x0, y + pad, x1, y + h - pad], radius=max(3, r - int(2 * s)), fill=fill)
        fg = (on_accent if is_on else text) if active else dim
        draw_text_center(draw, (x0 + x1) / 2, y + h / 2, label, f_ctrl, fg)
        register_area(areas, buttons, x0, y, x1, y + h, ss, f"{action_prefix}:{key}")


def render_card(
    scale,
    light,
    colours_str,
    ac,
    energy,
    online,
    error,
    settings=None,
    lang_key="en",
    title_override="",
):
    t = tr(lang_key)
    cfg_set = settings or DEFAULT_SETTINGS
    show_energy = cfg_set.get("ShowEnergy", "1") != "0"
    show_outdoor = cfg_set.get("ShowOutdoor", "1") != "0"
    card_title = title_override or t["title"]

    pal = parse_bgr_palette(colours_str, light)
    panel = (*pal["panel"], 255)
    surface = (*pal["surface"], 255)
    text = (*pal["text"], 255)
    dim = (*pal["dim"], 255)
    stroke = (*pal["stroke"], 255)
    accent = (*pal["blue"], 255)
    power_on = (*pal["power_on"], 255)
    on_power = (*pal["on_power"], 255)
    red = (*pal["red"], 255)
    amber = (*pal["amber"], 255)

    w_pt = 408
    ss = 2
    s = scale * ss
    W = int(round(w_pt * s))
    pad = int(round(16 * s))
    inner_w = W - pad * 2
    line_w = max(1, int(round(1 * s)))

    f_title = font_load(13.5 * s, bold=True)
    f_hero = font_load(36.0 * s, bold=True)
    f_step = font_load(18.0 * s, bold=True)
    # Matching legible size for Indoor, Outdoor, Usage, Last 24h and their values
    f_lbl = font_load(11.0 * s, bold=False)
    f_val = font_load(11.0 * s, bold=True)
    f_ctrl = font_load(10.0 * s, bold=True)

    is_on = bool(online and ac and ac.get("power_on"))
    has_energy = bool(online and show_energy and energy)

    hdr_h = int(round(26 * s))
    hero_h = int(round(46 * s))
    ambient_h = int(round(18 * s))
    lbl_h = int(round(17 * s))
    seg_h = int(round(29 * s))
    chip_h = int(round(26 * s))
    gap = int(round(6 * s))
    func_h = 2 * chip_h + gap
    sec_gap = int(round(12 * s))
    foot_h = int(round(18 * s))

    if not online or not ac:
        H = pad + hdr_h + int(round(18 * s)) + int(round(22 * s)) + int(round(18 * s)) + pad
    else:
        H = (
            pad + hdr_h + int(round(14 * s))
            + hero_h + int(round(8 * s))
            + ambient_h + int(round(14 * s))
            + line_w + sec_gap
            + lbl_h + seg_h + sec_gap          # Mode
            + lbl_h + seg_h + sec_gap          # Fan speed
            + lbl_h + seg_h + sec_gap          # Power limit + Swing
            + lbl_h + func_h + sec_gap         # 8 Functions (4x2)
            + lbl_h + seg_h + sec_gap          # Auto-off timer
            + line_w + int(round(10 * s)) + foot_h
            + pad
        )

    h_pt = H / s
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, W - 1, H - 1], radius=int(round(12 * s)), fill=panel, outline=stroke, width=line_w)

    out_w = int(round(w_pt * scale))
    out_h = int(round(h_pt * scale))
    areas = []
    buttons = {}

    # Header: centered [icon] title (clickable -> open dashboard), Power pill pinned right
    y = pad
    ic_px = int(round(18 * s))
    ic = make_ac_pixel_16(accent if is_on else dim, n=ic_px)
    t_bb = draw.textbbox((0, 0), card_title, font=f_title)
    t_w = t_bb[2] - t_bb[0]
    t_gap = int(round(8 * s))
    grp_w = ic_px + t_gap + t_w
    gx = (W - grp_w) // 2
    img.alpha_composite(ic, (gx, y + (hdr_h - ic_px) // 2))
    draw.text((gx + ic_px + t_gap, y + (hdr_h - (t_bb[3] - t_bb[1])) // 2 - t_bb[1]), card_title, font=f_title, fill=text)

    if online and ac:
        register_area(areas, buttons, gx - int(4 * s), y, gx + grp_w + int(4 * s), y + hdr_h, ss, "open")

        # Power icon button pinned far right (translucent circle: red to turn off, green to turn on)
        pbtn_sz = int(round(26 * s))
        pbtn_x = W - pad - pbtn_sz
        pbtn_y = y + (hdr_h - pbtn_sz) // 2
        pb_fg = red if is_on else power_on
        pb_bg = blend_rgb(pal["panel"], pb_fg[:3], 0.16)
        draw.ellipse([pbtn_x, pbtn_y, pbtn_x + pbtn_sz, pbtn_y + pbtn_sz], fill=pb_bg)
        draw_power_icon(draw, pbtn_x + pbtn_sz / 2, pbtn_y + pbtn_sz / 2 + int(round(0.6 * s)), pbtn_sz * 0.24, pb_fg, max(2, int(round(2.0 * s))))
        register_area(areas, buttons, pbtn_x, pbtn_y, pbtn_x + pbtn_sz, pbtn_y + pbtn_sz, ss, "toggle_power")

        # Status pill immediately to the left of the power button
        st_txt = t["self_clean"] if ac.get("self_clean_active") else (t["on"] if is_on else t["off"])
        sw = max(int(round(44 * s)), int(draw.textlength(st_txt, font=f_ctrl)) + int(round(18 * s)))
        sh = int(round(22 * s))
        sx = pbtn_x - int(round(8 * s)) - sw
        sy = y + (hdr_h - sh) // 2
        if ac.get("self_clean_active"):
            s_fill, s_fg = blend_rgb(pal["panel"], accent[:3], 0.16), accent
        elif is_on:
            s_fill, s_fg = blend_rgb(pal["panel"], pal["power_on"], 0.16), power_on
        else:
            s_fill, s_fg = surface, dim
        draw.rounded_rectangle([sx, sy, sx + sw, sy + sh], radius=sh // 2, fill=s_fill)
        draw_text_center(draw, sx + sw / 2, sy + sh / 2, st_txt, f_ctrl, s_fg)
    else:
        st_txt = t["offline"]
        st_w = draw.textlength(st_txt, font=f_ctrl) + int(round(18 * s))
        st_h = int(round(22 * s))
        sx0 = W - pad - st_w
        sy0 = y + (hdr_h - st_h) // 2
        draw.rounded_rectangle([sx0, sy0, W - pad, sy0 + st_h], radius=st_h // 2, fill=blend_rgb(pal["panel"], red[:3], 0.14))
        draw_text_center(draw, sx0 + st_w / 2, sy0 + st_h / 2, st_txt, f_ctrl, red)
        yy = pad + hdr_h + int(round(18 * s))
        draw.text((pad, yy), t["backend_unavailable"], font=f_val, fill=red)
        draw.text((pad, yy + int(round(22 * s))), t["backend_hint"], font=f_lbl, fill=dim)
        return img.resize((out_w, out_h), Image.Resampling.LANCZOS), areas, buttons

    # Hero: centered  [ − ]   23.0°   [ + ]
    y += hdr_h + int(round(14 * s))
    target_t = float(ac.get("target_temp") if ac.get("target_temp") is not None else 24.0)
    hero_txt = f"{target_t:.1f}°".replace(".", ",") if lang_key == "pt" else f"{target_t:.1f}°"
    h_bb = draw.textbbox((0, 0), hero_txt, font=f_hero)
    h_w = h_bb[2] - h_bb[0]
    st_sz = int(round(36 * s))
    st_gap = int(round(22 * s))
    ctrl_total_w = st_sz + st_gap + h_w + st_gap + st_sz
    minus_x = (W - ctrl_total_w) // 2
    hero_x = minus_x + st_sz + st_gap
    plus_x = hero_x + h_w + st_gap
    st_y = y + (hero_h - st_sz) // 2

    for sx, is_plus, act in ((minus_x, False, "temp_down"), (plus_x, True, "temp_up")):
        draw.rounded_rectangle([sx, st_y, sx + st_sz, st_y + st_sz], radius=int(round(8 * s)), fill=surface, outline=stroke, width=line_w)
        # Pixel-perfect geometric minus/plus bars centered on exact box center
        scx = sx + st_sz / 2
        scy = st_y + st_sz / 2
        arm = int(round(st_sz * 0.21))
        thick = max(2, int(round(st_sz * 0.075)))
        half_t = thick / 2
        fg_step = text if is_on else dim
        draw.rounded_rectangle([scx - arm, scy - half_t, scx + arm, scy + half_t], radius=max(1, int(half_t)), fill=fg_step)
        if is_plus:
            draw.rounded_rectangle([scx - half_t, scy - arm, scx + half_t, scy + arm], radius=max(1, int(half_t)), fill=fg_step)
        register_area(areas, buttons, sx, st_y, sx + st_sz, st_y + st_sz, ss, act)

    draw.text((hero_x - h_bb[0], y + (hero_h - (h_bb[3] - h_bb[1])) // 2 - h_bb[1]), hero_txt, font=f_hero, fill=text if is_on else dim)

    # Centered Indoor / Outdoor readings
    y += hero_h + int(round(8 * s))
    sp_lv = int(round(6 * s))
    sp_mid = int(round(28 * s))
    in_lbl, in_val = t["indoor"], fmt_temp(ac.get("indoor_temp"), lang_key)
    w_in_l = draw.textlength(in_lbl, font=f_lbl)
    w_in_v = draw.textlength(in_val, font=f_val)
    if show_outdoor:
        out_lbl, out_val = t["outdoor"], fmt_temp(ac.get("outdoor_temp"), lang_key)
        w_out_l = draw.textlength(out_lbl, font=f_lbl)
        w_out_v = draw.textlength(out_val, font=f_val)
        amb_w = w_in_l + sp_lv + w_in_v + sp_mid + w_out_l + sp_lv + w_out_v
        ax = (W - amb_w) / 2
        draw.text((ax, y), in_lbl, font=f_lbl, fill=dim)
        ax += w_in_l + sp_lv
        draw.text((ax, y), in_val, font=f_val, fill=text)
        ax += w_in_v + sp_mid
        draw.text((ax, y), out_lbl, font=f_lbl, fill=dim)
        ax += w_out_l + sp_lv
        draw.text((ax, y), out_val, font=f_val, fill=text)
    else:
        amb_w = w_in_l + sp_lv + w_in_v
        ax = (W - amb_w) / 2
        draw.text((ax, y), in_lbl, font=f_lbl, fill=dim)
        draw.text((ax + w_in_l + sp_lv, y), in_val, font=f_val, fill=text)

    # Divider
    y += ambient_h + int(round(14 * s))
    draw.line([(pad, y), (W - pad, y)], fill=stroke, width=line_w)
    y += line_w + sec_gap

    # Mode
    modes = [(m, t["modes"][m]) for m in (ac.get("supported_modes") or DEFAULT_MODES) if m in t["modes"]][:5]
    draw.text((pad, y), t["mode"], font=f_lbl, fill=dim)
    y += lbl_h
    draw_segmented(draw, areas, buttons, pad, y, inner_w, seg_h, modes, str(ac.get("mode", "")).lower(), "set_mode", pal, s, ss, f_ctrl, is_on=is_on)
    y += seg_h + sec_gap

    # Fan speed
    fans = [(f, t["fans"][f]) for f in (ac.get("supported_fan_speeds") or DEFAULT_FANS) if f in t["fans"]][:6]
    draw.text((pad, y), t["fan"], font=f_lbl, fill=dim)
    y += lbl_h
    draw_segmented(draw, areas, buttons, pad, y, inner_w, seg_h, fans, str(ac.get("fan_speed", "")).lower(), "set_fan", pal, s, ss, f_ctrl, is_on=is_on)
    y += seg_h + sec_gap

    # Power limit (Gear) + Swing
    gears = [(str(g), f"{g}%") for g in (ac.get("supported_rate_selects") or DEFAULT_GEARS)]
    gears.sort(key=lambda pair: int(pair[0]) if pair[0].isdigit() else 999)
    swings = [(sw, t["swings"][sw]) for sw in (ac.get("supported_swing_modes") or DEFAULT_SWINGS) if sw in t["swings"]][:4]
    col_gap = int(round(10 * s))
    lw = int(round(inner_w * 0.42))
    rw = inner_w - lw - col_gap
    draw.text((pad, y), t["power_limit"], font=f_lbl, fill=dim)
    draw.text((pad + lw + col_gap, y), t["swing"], font=f_lbl, fill=dim)
    y += lbl_h
    draw_segmented(draw, areas, buttons, pad, y, lw, seg_h, gears, str(ac.get("rate_select", "100")), "set_gear", pal, s, ss, f_ctrl, is_on=is_on)
    draw_segmented(draw, areas, buttons, pad + lw + col_gap, y, rw, seg_h, swings, str(ac.get("swing", "off")).lower(), "set_swing", pal, s, ss, f_ctrl, is_on=is_on)
    y += seg_h + sec_gap

    # 8 Functions (4x2)
    draw.text((pad, y), t["functions"], font=f_lbl, fill=dim)
    y += lbl_h
    col_w = (inner_w - gap * 3) / 4
    r_chip = int(round(12 * s))
    for idx, (flag, flabel) in enumerate(t["funcs"]):
        c = idx % 4
        row = idx // 4
        x0 = pad + c * (col_w + gap)
        y0 = y + row * (chip_h + gap)
        active = bool(ac.get(flag)) and (is_on or flag in ("display_on", "beep", "self_clean_active"))
        fill = blend_rgb(pal["panel"], pal["blue"], 0.16) if active else surface
        outline = accent if active else stroke
        fg = accent if active else dim
        draw.rounded_rectangle([x0, y0, x0 + col_w, y0 + chip_h], radius=r_chip, fill=fill, outline=outline, width=line_w)
        draw_text_center(draw, x0 + col_w / 2, y0 + chip_h / 2, flabel, f_ctrl, fg)
        act = "start_self_clean" if flag == "self_clean_active" else f"toggle_flag:{flag}"
        register_area(areas, buttons, x0, y0, x0 + col_w, y0 + chip_h, ss, act)
    y += func_h + sec_gap

    # Auto-off timer
    draw.text((pad, y), t["timer"], font=f_lbl, fill=dim)
    timer_lbl = fmt_timer_label(ac, t)
    if timer_lbl:
        draw_text_right(draw, W - pad, y, timer_lbl, f_ctrl, amber)
    y += lbl_h
    timer_items = list(TIMER_PRESETS) + ([("0", t["cancel"])] if ac.get("timer_off_at") else [])
    draw_segmented(draw, areas, buttons, pad, y, inner_w, seg_h, timer_items, "", "set_timer", pal, s, ss, f_ctrl, is_on=is_on)
    y += seg_h + sec_gap

    # Footer: matching font size/weight with Indoor / Outdoor (kWh only, no currency)
    draw.line([(pad, y), (W - pad, y)], fill=stroke, width=line_w)
    y += line_w + int(round(10 * s))
    watts_val = ac.get("watts") if ac.get("watts") is not None else ac.get("estimated_watts")
    watts_txt = f"{int(round(float(watts_val)))} W" if (is_on and watts_val is not None) else "0 W"
    u_lbl = t["usage"]
    draw.text((pad, y), u_lbl, font=f_lbl, fill=dim)
    draw.text((pad + draw.textlength(u_lbl, font=f_lbl) + sp_lv, y), watts_txt, font=f_val, fill=accent if is_on else dim)

    if has_energy:
        kwh = float(energy.get("kwh") or 0)
        kwh_str = (f"{kwh:.2f}".replace(".", ",") if lang_key == "pt" else f"{kwh:.2f}") + " kWh"
        k_lbl = t["last_24h"]
        w_kv = draw.textlength(kwh_str, font=f_val)
        w_kl = draw.textlength(k_lbl, font=f_lbl)
        draw.text((W - pad - w_kv, y), kwh_str, font=f_val, fill=text)
        draw.text((W - pad - w_kv - sp_lv - w_kl, y), k_lbl, font=f_lbl, fill=dim)

    return img.resize((out_w, out_h), Image.Resampling.LANCZOS), areas, buttons


def to_bgra_premul(img):
    rgba = img.convert("RGBA")
    raw = rgba.tobytes()
    out = bytearray(len(raw))
    for i in range(0, len(raw), 4):
        r, g, b, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
        if a == 255:
            out[i], out[i + 1], out[i + 2], out[i + 3] = b, g, r, 255
        elif a == 0:
            continue
        else:
            out[i] = (b * a + 127) // 255
            out[i + 1] = (g * a + 127) // 255
            out[i + 2] = (r * a + 127) // 255
            out[i + 3] = a
    return bytes(out)


def write_to_mmap(tag, img):
    w, h = img.size
    if w * h > MAX_PIXELS:
        return 0, 0
    buf = to_bgra_premul(img)
    if tag not in memory_maps:
        memory_maps[tag] = mmap.mmap(-1, MMAP_SIZE, tagname=tag)
    mm = memory_maps[tag]
    mm[: len(buf)] = buf
    return w, h


def handle_draw(rest):
    parts = rest.split(" ", 8)
    if len(parts) < 8:
        return
    key, view, h_str, scale_str, light_str, _room, mem_tag, colours = parts[:8]
    scale = float(scale_str or "1")
    light = light_str == "1"
    h_px = int(h_str or "0")
    cfg = load_config()

    with state_lock:
        ac = state["ac"]
        energy = state["energy"]
        online = state["online"]
        error = state["error"]
        settings = dict(state["settings"])
        lang_key = state["lang"]
        look = state["look"]

    if view == "0":
        img = render_taskbar_icon(h_px, scale, light, ac, online, mono=False)
        w, h = write_to_mmap(mem_tag, img)
        emit({"drawn": key, "w": w, "h": h, "next": 0, "look": look, "areas": [[0, 0, w, h]], "backed": False})
    elif view in ("1", "2"):
        img, areas, buttons = render_card(
            scale,
            light,
            colours,
            ac,
            energy,
            online,
            error,
            settings=settings,
            lang_key=lang_key,
            title_override=cfg.get("title", ""),
        )
        with state_lock:
            state["area_actions"] = buttons
        w, h = write_to_mmap(mem_tag, img)
        emit({"drawn": key, "w": w, "h": h, "next": 0, "look": look, "areas": areas, "backed": True})
    elif view in ("3", "4"):
        img = render_taskbar_icon(h_px, scale, light, ac, online, mono=True)
        w, h = write_to_mmap(mem_tag, img)
        emit({"drawn": key, "w": w, "h": h, "next": 0, "look": look, "areas": [], "backed": False})
    else:
        emit({"drawn": key})


def run_preview(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    sample_ac = {
        "power_on": True,
        "target_temp": 23.0,
        "indoor_temp": 24.8,
        "outdoor_temp": 30.2,
        "mode": "cool",
        "fan_speed": "auto",
        "swing": "vertical",
        "rate_select": "75",
        "eco": True,
        "turbo": False,
        "sleep": False,
        "breeze_away": False,
        "purifier": True,
        "display_on": True,
        "beep": False,
        "self_clean_active": False,
        "timer_off_at": "23:30",
        "watts": 640.0,
    }
    sample_energy = {"kwh": 4.82}

    card_en_dark, areas_en, btns_en = render_card(1.5, False, "", sample_ac, sample_energy, True, None, lang_key="en")
    card_en_dark.save(os.path.join(out_dir, "ac_opt1_final_en_dark.png"))
    card_en_light, _, _ = render_card(1.5, True, "", sample_ac, sample_energy, True, None, lang_key="en")
    card_en_light.save(os.path.join(out_dir, "ac_opt1_final_en_light.png"))
    card_pt_dark, _, _ = render_card(1.5, False, "", sample_ac, sample_energy, True, None, lang_key="pt")
    card_pt_dark.save(os.path.join(out_dir, "ac_opt1_final_pt_dark.png"))
    sample_off = dict(sample_ac, power_on=False)
    card_off_dark, _, _ = render_card(1.5, False, "", sample_off, sample_energy, True, None, lang_key="en")
    card_off_dark.save(os.path.join(out_dir, "ac_opt1_final_off_dark.png"))
    print(f"Preview saved to {out_dir} ({len(areas_en)} interactive areas)")


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--preview":
        run_preview(sys.argv[2])
        return

    with state_lock:
        state["settings"] = load_settings()
        if not os.path.exists(LOCAL_SETTINGS_PATH):
            save_settings(state["settings"])
        lang_key = state["lang"]

    emit({"readings": [{"widget": "ac", "text": "off", "label": "", "click": "open"}]})
    emit_menu(None, False, lang_key)
    threading.Thread(target=poll_loop, daemon=True).start()

    for line in sys.stdin:
        word, _, rest = line.rstrip("\n").partition(" ")
        if word == "draw":
            try:
                handle_draw(rest)
            except Exception as exc:
                print(f"draw error: {exc}", file=sys.stderr, flush=True)
                key = rest.split(" ", 1)[0] if rest else "ac"
                emit({"drawn": key})
        elif word == "set":
            key, _, val = rest.partition(" ")
            key, val = key.strip(), val.strip()
            if key:
                with state_lock:
                    if val == "":
                        state["settings"].pop(key, None)
                    else:
                        state["settings"][key] = val
                    save_settings(state["settings"])
                    state["look"] += 1
                emit({"redraw": True})
        elif word in ("toggle_power", "temp_down", "temp_up", "open"):
            dispatch_action(word)
        elif word in ("press", "click"):
            tokens = rest.strip().split()
            idx = int(tokens[-1]) if tokens and tokens[-1].isdigit() else None
            if idx is not None:
                with state_lock:
                    action = state["area_actions"].get(idx)
                if action:
                    dispatch_action(action)
                    continue
            dispatch_action("open")
        elif word == "values":
            with state_lock:
                state["show_values"] = rest.strip() != "0"
                state["look"] += 1
            emit({"redraw": True})
        elif word == "lang":
            new_lang = resolve_lang(rest)
            with state_lock:
                changed = new_lang != state["lang"]
                state["lang"] = new_lang
                ac = state["ac"]
                online = state["online"]
                if changed:
                    state["look"] += 1
            if changed:
                emit_menu(ac, online, new_lang)
                emit({"redraw": True})
    os._exit(0)


if __name__ == "__main__":
    main()
