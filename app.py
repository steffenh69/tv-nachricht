import json
import time
import threading
import urllib.parse
import requests
from flask import Flask, jsonify, render_template, request, send_file, redirect, url_for, session
from functools import wraps
import io

with open("config.json") as f:
    cfg = json.load(f)

HA_URL        = cfg["ha_url"]
HA_TOKEN      = cfg["ha_token"]
TV_ENTITY     = cfg["tv_entity"]       # Philips JS integration
TV_ENTITY_2   = cfg["tv_entity_2"]     # Universal / IR
TTS_ENTITY    = cfg["tts_entity"]      # tts.google_translate_en_com
LOCAL_IP      = cfg["local_ip"]
PORT          = cfg["port"]
NOTIF_SECS    = cfg["notification_duration"]
USERNAME      = cfg["username"]
PASSWORD      = cfg["password"]

app = Flask(__name__)
app.secret_key = cfg.get("secret_key", "dev-key-change-in-production")


# ── Auth helpers ─────────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function


# ── HA helpers ────────────────────────────────────────────────────────────────

def ha_headers():
    return {"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"}

def ha_get(path):
    r = requests.get(f"{HA_URL}/api/{path}", headers=ha_headers(), timeout=6)
    r.raise_for_status()
    return r.json()

def ha_post(path, payload):
    r = requests.post(f"{HA_URL}/api/{path}", headers=ha_headers(), json=payload, timeout=6)
    r.raise_for_status()
    return r.json()


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = request.form.get("username", "")
        pwd = request.form.get("password", "")
        if user == USERNAME and pwd == PASSWORD:
            session["logged_in"] = True
            return redirect(url_for("index"))
        else:
            return render_template("login.html", error="Ungültige Anmeldedaten")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.pop("logged_in", None)
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return render_template("index.html")


@app.route("/screen")
def screen():
    """Full-screen notification page – displayed on the TV via play_media."""
    msg = request.args.get("msg", "")
    duration = int(request.args.get("dur", NOTIF_SECS))
    return render_template("screen.html", message=msg, duration=duration)


@app.route("/api/tv_status")
@login_required
def tv_status():
    try:
        state = ha_get(f"states/{TV_ENTITY}")
        s = state["state"]
        on = s in ("on", "playing", "paused", "idle")
        return jsonify({
            "ok": True,
            "state": s,
            "on": on,
            "friendly_name": state["attributes"].get("friendly_name", "TV"),
            "volume": state["attributes"].get("volume_level"),
            "source": state["attributes"].get("source"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/turn_on", methods=["POST"])
@login_required
def turn_on():
    try:
        ha_post("services/media_player/turn_on", {"entity_id": TV_ENTITY})
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/turn_off", methods=["POST"])
@login_required
def turn_off():
    try:
        ha_post("services/media_player/turn_off", {"entity_id": TV_ENTITY})
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/send_notification", methods=["POST"])
@login_required
def send_notification():
    data    = request.get_json()
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"ok": False, "error": "Kein Text angegeben"}), 400

    # ── 1. Save current TV state ──────────────────────────────────────────
    try:
        state        = ha_get(f"states/{TV_ENTITY}")
        saved_state  = state["state"]
        saved_source = state["attributes"].get("source", "Watch TV")
        saved_volume = state["attributes"].get("volume_level", 0.25)
        was_on       = saved_state not in ("off", "unavailable", "unknown", "standby")
    except Exception:
        saved_source = "Watch TV"
        saved_volume = 0.25
        was_on       = False

    # ── 2. Turn on if needed ──────────────────────────────────────────────
    if not was_on:
        try:
            ha_post("services/media_player/turn_on", {"entity_id": TV_ENTITY})
            time.sleep(4)   # wait for boot
        except Exception:
            pass

    # ── 3. Boost volume for notification (min 45%) ────────────────────────
    notif_volume = max(0.45, saved_volume)
    try:
        ha_post("services/media_player/volume_set", {
            "entity_id": TV_ENTITY,
            "volume_level": notif_volume
        })
        time.sleep(0.3)
    except Exception:
        pass

    # ── 4. Visual: cast the notification screen onto the TV ───────────────
    screen_url = (
        f"http://{LOCAL_IP}:{PORT}/screen"
        f"?msg={urllib.parse.quote(message)}"
        f"&dur={NOTIF_SECS}"
    )
    try:
        ha_post("services/media_player/play_media", {
            "entity_id": TV_ENTITY,
            "media_content_id": screen_url,
            "media_content_type": "url"
        })
        time.sleep(0.5)
    except Exception:
        pass

    # ── 5. Audio: TTS via Google Translate ────────────────────────────────
    try:
        ha_post("services/tts/speak", {
            "entity_id": TTS_ENTITY,
            "media_player_entity_id": TV_ENTITY,
            "message": message,
            "language": "de",
            "cache": False
        })
    except Exception:
        # Fallback: cloud_say (Nabu Casa)
        try:
            ha_post("services/tts/cloud_say", {
                "entity_id": TV_ENTITY,
                "message": message,
                "language": "de-DE"
            })
        except Exception:
            pass

    # ── 6. Restore after notification duration ────────────────────────────
    def restore():
        time.sleep(NOTIF_SECS + 2)
        try:
            # Restore volume
            ha_post("services/media_player/volume_set", {
                "entity_id": TV_ENTITY,
                "volume_level": saved_volume
            })
        except Exception:
            pass
        if was_on:
            # Restore source
            try:
                ha_post("services/media_player/select_source", {
                    "entity_id": TV_ENTITY_2,
                    "source": saved_source
                })
            except Exception:
                pass
        else:
            # Was off → turn off again
            try:
                ha_post("services/media_player/turn_off", {"entity_id": TV_ENTITY})
            except Exception:
                pass

    threading.Thread(target=restore, daemon=True).start()

    return jsonify({"ok": True, "was_on": was_on, "saved_source": saved_source})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, debug=False)
