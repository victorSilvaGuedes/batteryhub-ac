import json
import mmap
import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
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
SUPPORTED_MODES_DEFAULT = ["auto", "cool", "dry", "fan", "heat"]
QUICK_FLAGS = ["eco", "turbo", "sleep"]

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
        "fan": "Fan",
        "swing": "Swing",
        "usage": "Usage",
        "last_24h": "Last 24h",
        "backend_unavailable": "Local backend unavailable",
        "backend_hint": "Start your AC backend on port 8000.",
        "led_off": "LED off",
        "muted": "Muted",
        "purifier": "Purifier",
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
            "medium": "Medium",
            "high": "High",
            "turbo": "Turbo",
        },
        "swings": {
            "off": "Off",
            "vertical": "Vertical",
            "horizontal": "Horizontal",
            "both": "Both",
        },
        "flags": {
            "eco": "Eco",
            "turbo": "Turbo",
            "sleep": "Sleep",
        },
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
        "fan": "Ventilação",
        "swing": "Swing",
        "usage": "Consumo",
        "last_24h": "Últimas 24h",
        "backend_unavailable": "Backend local indisponível",
        "backend_hint": "Inicie o servidor do ar-condicionado na porta 8000.",
        "led_off": "LED off",
        "muted": "Mudo",
        "purifier": "Purificador",
        "modes": {
            "auto": "Auto",
            "cool": "Gelar",
            "dry": "Secar",
            "fan": "Vent.",
            "heat": "Aquec.",
        },
        "fans": {
            "auto": "Auto",
            "silent": "Silencioso",
            "low": "Baixa",
            "medium": "Média",
            "high": "Alta",
            "turbo": "Turbo",
        },
        "swings": {
            "off": "Desl.",
            "vertical": "Vertical",
            "horizontal": "Horizontal",
            "both": "Ambos",
        },
        "flags": {
            "eco": "Eco",
            "turbo": "Turbo",
            "sleep": "Sleep",
        },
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
        "currency": "",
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
                if data.get("currency"):
                    cfg["currency"] = str(data["currency"]).strip().upper()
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


# Hallmark theme tokens — single palette block, no stray hex values downstream.
def parse_bgr_palette(colours_str, light):
    if light:
        pal = {
            "panel": (246, 243, 237),
            "surface": (236, 231, 222),
            "text": (22, 21, 19),
            "dim": (104, 98, 89),
            "stroke": (218, 211, 200),
            "accent": (2, 132, 199),
            "blue": (2, 132, 199),
            "red": (180, 35, 24),
            "track": (212, 206, 196),
            "green": (6, 118, 71),
            "on_accent": (255, 255, 255),
        }
    else:
        pal = {
            "panel": (17, 18, 21),
            "surface": (28, 30, 36),
            "text": (244, 244, 245),
            "dim": (148, 152, 163),
            "stroke": (42, 45, 54),
            "accent": (56, 189, 248),
            "blue": (56, 189, 248),
            "red": (248, 113, 113),
            "track": (52, 56, 66),
            "green": (52, 211, 153),
            "on_accent": (12, 16, 22),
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
    n = float(val)
    if abs(n - round(n)) < 0.05:
        return f"{int(round(n))}°C"
    s = f"{n:.1f}°C"
    return s.replace(".", ",") if lang_key == "pt" else s


def fmt_cost(energy, currency_hint=""):
    if energy is None:
        return ""
    if "cost_brl" in energy and energy.get("cost_brl") is not None and (not currency_hint or currency_hint == "BRL"):
        n = float(energy.get("cost_brl") or 0)
        return f"R$ {n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    raw = energy.get("cost")
    if raw is None:
        return ""
    n = float(raw or 0)
    if currency_hint == "BRL":
        return f"R$ {n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if currency_hint == "EUR":
        return f"€{n:,.2f}"
    if currency_hint == "GBP":
        return f"£{n:,.2f}"
    return f"${n:,.2f}"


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
    currency_hint="",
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
    green = (*pal["green"], 255)
    red = (*pal["red"], 255)
    on_accent = (*pal["on_accent"], 255)

    w_pt = 360
    ss = 2
    s = scale * ss
    W = int(round(w_pt * s))
    pad = int(round(18 * s))
    line_w = max(1, int(round(1 * s)))

    f_title = font_load(13.5 * s, bold=True)
    f_hero = font_load(34.0 * s, bold=True)
    f_step = font_load(17.0 * s, bold=True)
    f_lbl = font_load(11.0 * s, bold=False)
    f_val = font_load(11.5 * s, bold=True)
    f_ctrl = font_load(10.5 * s, bold=True)
    f_small = font_load(10.5 * s, bold=False)

    is_on = bool(online and ac and ac.get("power_on"))
    has_energy = bool(online and show_energy and energy)

    cur_mode = str(ac.get("mode", "")).lower() if ac else ""
    modes = [m for m in (ac.get("supported_modes") or SUPPORTED_MODES_DEFAULT) if m in t["modes"]][:5] if ac else []
    fan_txt = t["fans"].get(str(ac.get("fan_speed", "")).lower(), str(ac.get("fan_speed", "—"))) if ac else "—"
    swing_txt = t["swings"].get(str(ac.get("swing", "")).lower(), str(ac.get("swing", "—"))) if ac else "—"
    watts_val = (ac.get("watts") if ac.get("watts") is not None else ac.get("estimated_watts")) if ac else None
    watts_txt = f"{int(round(float(watts_val)))} W" if (is_on and watts_val is not None) else "0 W"

    readonly_info = []
    if online and ac:
        if ac.get("purifier"):
            readonly_info.append(t["purifier"])
        if ac.get("display_on") is False:
            readonly_info.append(t["led_off"])
        if ac.get("beep") is False:
            readonly_info.append(t["muted"])

    info_rows = [
        (t["fan"], fan_txt, text),
        (t["swing"], swing_txt, text),
        (t["usage"], watts_txt, accent if is_on else dim),
    ]

    # Measure vertical rhythm before painting so top & bottom breathing room match exactly.
    measure_img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    m_draw = ImageDraw.Draw(measure_img)
    title_bb = m_draw.textbbox((0, 0), card_title, font=f_title)
    hdr_y = pad - title_bb[1]
    hdr_h = title_bb[3] - title_bb[1]
    foot_bb = m_draw.textbbox((0, 0), f"{t['last_24h']}  0.00 kWh", font=f_small)

    hero_h = int(round(48 * s))
    seg_h = int(round(30 * s))
    chip_h = int(round(26 * s))
    row_step = int(round(22 * s))
    gap_lg = int(round(14 * s))
    gap_md = int(round(12 * s))

    if not online or not ac:
        err_yy = pad + hdr_h + int(round(20 * s))
        err_bb = m_draw.textbbox((0, 0), t["backend_hint"], font=f_small)
        H = err_yy + int(round(22 * s)) + err_bb[3] + pad
    else:
        flow_y = pad + hdr_h + gap_lg
        flow_y += hero_h + gap_lg          # hero + temp stepper
        flow_y += seg_h + gap_md           # mode segmented control
        flow_y += chip_h + gap_lg          # quick toggle chips (Eco / Turbo / Sleep)
        flow_y += line_w + gap_md          # divider
        flow_y += len(info_rows) * row_step
        if readonly_info:
            flow_y += int(round(4 * s)) + int(round(22 * s))
        flow_y += line_w + int(round(10 * s)) + (foot_bb[3] - foot_bb[1])
        H = flow_y + pad

    h_pt = H / s
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, W - 1, H - 1], radius=int(round(12 * s)), fill=panel, outline=stroke, width=line_w)

    out_w = int(round(w_pt * scale))
    out_h = int(round(h_pt * scale))
    areas = []
    buttons = {}

    # Header: icon + title (clickable -> open dashboard) + interactive Power button
    ic_px = int(round(16 * s))
    ic = make_ac_pixel_16(accent if is_on else dim, n=ic_px)
    img.alpha_composite(ic, (pad, pad + max(0, (hdr_h - ic_px) // 2)))
    title_x = pad + ic_px + int(round(8 * s))
    draw.text((title_x, hdr_y), card_title, font=f_title, fill=text)

    if online and ac:
        title_w = draw.textlength(card_title, font=f_title)
        register_area(areas, buttons, pad, pad - int(4 * s), title_x + title_w + int(4 * s), pad + hdr_h + int(4 * s), ss, "open")

        btn_txt = t["on"] if is_on else t["off"]
        if ac.get("self_clean_active"):
            btn_txt = t["self_clean"]
        btn_w = max(int(round(56 * s)), int(draw.textlength(btn_txt, font=f_ctrl)) + int(round(22 * s)))
        btn_h = int(round(24 * s))
        bx0 = W - pad - btn_w
        by0 = pad + (hdr_h - btn_h) // 2
        if ac.get("self_clean_active"):
            btn_fill, btn_fg, btn_out = blend_rgb(pal["panel"], accent[:3], 0.18), accent, accent
        elif is_on:
            btn_fill, btn_fg, btn_out = green, on_accent, green
        else:
            btn_fill, btn_fg, btn_out = surface, dim, stroke
        draw.rounded_rectangle([bx0, by0, W - pad, by0 + btn_h], radius=btn_h // 2, fill=btn_fill, outline=btn_out, width=line_w)
        draw_text_center(draw, bx0 + btn_w / 2, by0 + btn_h / 2, btn_txt, f_ctrl, btn_fg)
        register_area(areas, buttons, bx0, by0, W - pad, by0 + btn_h, ss, "toggle_power")
    else:
        st_txt = t["offline"]
        st_w = draw.textlength(st_txt, font=f_ctrl) + int(round(18 * s))
        st_h = int(round(22 * s))
        sx0 = W - pad - st_w
        sy0 = pad + (hdr_h - st_h) // 2
        draw.rounded_rectangle([sx0, sy0, W - pad, sy0 + st_h], radius=st_h // 2, fill=blend_rgb(pal["panel"], red[:3], 0.14))
        draw_text_center(draw, sx0 + st_w / 2, sy0 + st_h / 2, st_txt, f_ctrl, red)
        yy = pad + hdr_h + int(round(20 * s))
        draw.text((pad, yy), t["backend_unavailable"], font=f_val, fill=red)
        draw.text((pad, yy + int(round(22 * s))), t["backend_hint"], font=f_small, fill=dim)
        return img.resize((out_w, out_h), Image.Resampling.LANCZOS), areas, buttons

    # Hero row: target temp + [-] [+] stepper + right-aligned ambient readings
    yy = pad + hdr_h + gap_lg
    target_t = ac.get("target_temp")
    hero_txt = fmt_temp(target_t, lang_key).replace("°C", "°")
    hero_bb = draw.textbbox((0, 0), hero_txt, font=f_hero)
    hero_w = hero_bb[2] - hero_bb[0]
    hero_y = yy + (hero_h - (hero_bb[3] - hero_bb[1])) // 2 - hero_bb[1]
    draw.text((pad, hero_y), hero_txt, font=f_hero, fill=text if is_on else dim)

    # Stepper controls beside target temperature
    step_sz = int(round(30 * s))
    step_gap = int(round(6 * s))
    step_y = yy + (hero_h - step_sz) // 2
    minus_x = pad + hero_w + int(round(14 * s))
    plus_x = minus_x + step_sz + step_gap
    for sx, label, act in ((minus_x, "−", "temp_down"), (plus_x, "+", "temp_up")):
        draw.rounded_rectangle(
            [sx, step_y, sx + step_sz, step_y + step_sz],
            radius=int(round(8 * s)),
            fill=surface,
            outline=stroke,
            width=line_w,
        )
        draw_text_center(draw, sx + step_sz / 2, step_y + step_sz / 2, label, f_step, text if is_on else dim)
        register_area(areas, buttons, sx, step_y, sx + step_sz, step_y + step_sz, ss, act)

    indoor_str = f"{t['indoor']}  {fmt_temp(ac.get('indoor_temp'), lang_key)}"
    draw_text_right(draw, W - pad, yy + int(round(6 * s)), indoor_str, f_lbl, text)
    if show_outdoor:
        outdoor_str = f"{t['outdoor']}  {fmt_temp(ac.get('outdoor_temp'), lang_key)}"
        draw_text_right(draw, W - pad, yy + int(round(26 * s)), outdoor_str, f_lbl, dim)

    # Mode segmented control (single clean rail, no nested cards)
    yy += hero_h + gap_lg
    inner_w = W - pad * 2
    draw.rounded_rectangle([pad, yy, W - pad, yy + seg_h], radius=int(round(8 * s)), fill=surface, outline=stroke, width=line_w)
    if modes:
        seg_pad = int(round(3 * s))
        slot_w = (inner_w - seg_pad * 2) / len(modes)
        for i, m in enumerate(modes):
            mx0 = pad + seg_pad + slot_w * i
            mx1 = mx0 + slot_w
            active = m == cur_mode
            if active:
                draw.rounded_rectangle(
                    [mx0, yy + seg_pad, mx1, yy + seg_h - seg_pad],
                    radius=int(round(6 * s)),
                    fill=accent if is_on else blend_rgb(pal["surface"], pal["text"], 0.14),
                )
            fg = (on_accent if is_on else text) if active else dim
            draw_text_center(draw, (mx0 + mx1) / 2, yy + seg_h / 2, t["modes"][m], f_ctrl, fg)
            register_area(areas, buttons, mx0, yy, mx1, yy + seg_h, ss, f"set_mode:{m}")

    # Quick toggle chips (Eco / Turbo / Sleep)
    yy += seg_h + gap_md
    chip_gap = int(round(8 * s))
    chip_w = (inner_w - chip_gap * (len(QUICK_FLAGS) - 1)) / len(QUICK_FLAGS)
    for i, flag in enumerate(QUICK_FLAGS):
        cx0 = pad + i * (chip_w + chip_gap)
        cx1 = cx0 + chip_w
        active = bool(ac.get(flag)) and is_on
        if active:
            fill = blend_rgb(pal["panel"], accent[:3], 0.16)
            outline = accent
            fg = accent
        else:
            fill = surface
            outline = stroke
            fg = dim
        draw.rounded_rectangle([cx0, yy, cx1, yy + chip_h], radius=chip_h // 2, fill=fill, outline=outline, width=line_w)
        draw_text_center(draw, (cx0 + cx1) / 2, yy + chip_h / 2, t["flags"][flag], f_ctrl, fg)
        register_area(areas, buttons, cx0, yy, cx1, yy + chip_h, ss, f"toggle_flag:{flag}")

    # Divider + concise status rows
    yy += chip_h + gap_lg
    draw.line([(pad, yy), (W - pad, yy)], fill=stroke, width=line_w)
    yy += line_w + gap_md
    for lbl, val, v_col in info_rows:
        draw.text((pad, yy), lbl, font=f_lbl, fill=dim)
        draw_text_right(draw, W - pad, yy - int(round(1 * s)), val, f_val, v_col)
        yy += row_step

    if readonly_info:
        yy += int(round(4 * s))
        draw.text((pad, yy), "   ".join(readonly_info), font=f_small, fill=dim)
        yy += int(round(22 * s))

    # Footer: 24h energy summary (if enabled) + subtle Open dashboard action
    draw.line([(pad, yy), (W - pad, yy)], fill=stroke, width=line_w)
    yy += line_w + int(round(10 * s)) - foot_bb[1]
    if has_energy:
        kwh = float(energy.get("kwh") or 0)
        kwh_str = f"{kwh:.2f}".replace(".", ",") if lang_key == "pt" else f"{kwh:.2f}"
        draw.text((pad, yy), f"{t['last_24h']}  {kwh_str} kWh", font=f_small, fill=dim)
        cost_str = fmt_cost(energy, currency_hint)
        if cost_str:
            draw_text_right(draw, W - pad, yy, cost_str, f_small, text)
    else:
        open_txt = t["open_dashboard"]
        open_w = draw.textlength(open_txt, font=f_ctrl)
        draw.text((W - pad - open_w, yy), open_txt, font=f_ctrl, fill=accent)
        register_area(areas, buttons, W - pad - open_w - int(4 * s), yy - int(4 * s), W - pad, yy + int(16 * s), ss, "open")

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
            currency_hint=cfg.get("currency", ""),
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
        "eco": True,
        "turbo": False,
        "sleep": False,
        "purifier": True,
        "self_clean_active": False,
        "watts": 640.0,
    }
    sample_energy_en = {"kwh": 4.82, "cost": 0.96}
    sample_energy_pt = {"kwh": 4.82, "cost_brl": 4.43}

    card_en_dark, areas_en, btns_en = render_card(1.5, False, "", sample_ac, sample_energy_en, True, None, lang_key="en")
    card_en_dark.save(os.path.join(out_dir, "ac_interactive_en_dark.png"))
    card_en_light, _, _ = render_card(1.5, True, "", sample_ac, sample_energy_en, True, None, lang_key="en")
    card_en_light.save(os.path.join(out_dir, "ac_interactive_en_light.png"))
    card_pt_dark, _, _ = render_card(1.5, False, "", sample_ac, sample_energy_pt, True, None, lang_key="pt")
    card_pt_dark.save(os.path.join(out_dir, "ac_interactive_pt_dark.png"))
    print(f"Preview saved to {out_dir} ({len(areas_en)} interactive areas: {btns_en})")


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
            idx = None
            if tokens:
                last = tokens[-1]
                if last.isdigit():
                    idx = int(last)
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
