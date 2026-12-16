#!/usr/bin/env python3

from flask import Flask, request, jsonify, Response
import os
import re
import hmac
import tempfile
import subprocess
import threading
import time
from functools import wraps

app = Flask(__name__)

BASE = "/root/crossover"
FREQ_FILE = BASE + "/crossover_freq.conf"
GAIN_FILE = BASE + "/tweeter_gain.conf"
PASSWORD_FILE = BASE + "/web/password.conf"
SERVICE = "/usr/local/bin/crossoverd-service"
AUDIO_CONTROL_FILE = BASE + "/audio-control.sh"


def load_output_mode():
    try:
        with open(AUDIO_CONTROL_FILE) as f:
            for line in f:
                match = re.match(
                    r"""^OUTPUT_MODE=["']?(ON|OFF)["']?\s*$""",
                    line.strip()
                )
                if match:
                    return match.group(1) == "ON"
    except OSError:
        pass

    return True


def save_output_mode(enabled):
    mode = "ON" if enabled else "OFF"

    with open(AUDIO_CONTROL_FILE) as f:
        lines = f.readlines()

    found = False
    for i, line in enumerate(lines):
        if line.strip().startswith("OUTPUT_MODE="):
            lines[i] = 'OUTPUT_MODE="' + mode + '"\n'
            found = True
            break

    if not found:
        for i, line in enumerate(lines):
            if line.startswith("DIR="):
                lines.insert(i + 1, 'OUTPUT_MODE="' + mode + '"\n')
                found = True
                break

    if not found:
        raise RuntimeError("Could not find DIR setting in audio-control.sh")

    original_mode = os.stat(AUDIO_CONTROL_FILE).st_mode & 0o777
    fd, temp_path = tempfile.mkstemp(
        dir=os.path.dirname(AUDIO_CONTROL_FILE)
    )

    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())

        os.chmod(temp_path, original_mode)
        os.replace(temp_path, AUDIO_CONTROL_FILE)

    except Exception:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


renderer_lock = threading.Lock()
current_crossover_enabled = load_output_mode()


# --------------------------------------------------
# Authentication
# --------------------------------------------------

def authenticated():
    auth = request.authorization

    if not auth or auth.type.lower() != "basic":
        return False

    try:
        with open(PASSWORD_FILE, "r") as f:
            password = f.read().strip()
    except OSError:
        return False

    return hmac.compare_digest(auth.password or "", password)


def require_auth(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)
    return wrapper


# --------------------------------------------------
# Configuration handling
# --------------------------------------------------

def read_settings():
    with open(FREQ_FILE) as f:
        frequency = int(f.read().strip())

    with open(GAIN_FILE) as f:
        gain = float(f.read().strip())

    return frequency, gain


def atomic_write(path, value):
    directory = os.path.dirname(path)

    fd, temp_path = tempfile.mkstemp(dir=directory)

    try:
        with os.fdopen(fd, "w") as f:
            f.write(str(value) + "\n")
            f.flush()
            os.fsync(f.fileno())

        os.chmod(temp_path, 0o644)
        os.replace(temp_path, path)

    except Exception:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


def switch_renderer_output(enabled):
    device = "hw:Loopback,0,0" if enabled else "hw:DAC,0"
    airplay_device = "hw:Loopback,0" if enabled else "hw:DAC,0"

    # Stop the three existing renderer processes.
    for process in ("gmediarender", "shairport-sync", "squeezelite"):
        subprocess.run(
            ["pkill", "-x", process],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )

    time.sleep(1)

    # Recreate the same GMediaRender identity used at boot.
    with open("/sys/class/net/eth0/address") as f:
        mac = f.read().strip()

    uuid = "00000000-0000-4000-8000-" + mac.replace(":", "")

    interface = subprocess.check_output(
        ["ifconfig", "eth0"], text=True
    )
    match = re.search(r"inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", interface)
    ip = match.group(1) if match else ""

    # Start GMediaRender.
    subprocess.Popen(
        [
            "gmediarender", "-d",
            "-u", uuid,
            "-f", "GDis DAC on " + ip,
            "--gstout-initial-volume-db=-12",
            "--gstout-audiosink=alsasink",
            "--gstout-audiodevice=" + device
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

    time.sleep(1)

    # Start AirPlay renderer.
    subprocess.Popen(
        [
            "shairport-sync", "-d",
            "-a", "GDis_DAC",
            "-d", airplay_device
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

    time.sleep(1)

    # Start Squeezelite.
    subprocess.Popen(
        [
            "squeezelite",
            "-o", device,
            "-n", "GDis_DAC",
            "-C", "5"
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )


# --------------------------------------------------
# Web interface
# --------------------------------------------------

HTML = r"""
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1">

<title>Digital Crossover</title>

<style>
* {
    box-sizing: border-box;
}

body {
    background: #101419;
    color: #e8edf2;
    font-family: Arial, sans-serif;
    margin: 0;
    padding: 20px;
}

.container {
    max-width: 650px;
    margin: 30px auto;
}

h1 {
    text-align: center;
    font-size: 27px;
    margin-bottom: 5px;
}

.subtitle {
    text-align: center;
    color: #8995a2;
    margin-bottom: 35px;
}

.card {
    background: #1b232c;
    border: 1px solid #303b48;
    border-radius: 12px;
    padding: 25px;
    margin-bottom: 20px;
}

.label {
    color: #aab6c3;
    font-size: 15px;
    margin-bottom: 15px;
}

.value {
    font-size: 36px;
    font-weight: bold;
    text-align: center;
    margin: 15px 0 25px;
}

.unit {
    font-size: 17px;
    color: #aab6c3;
}

input[type=range] {
    width: 100%;
    cursor: pointer;
    accent-color: #25b9a2;
}

.limits {
    display: flex;
    justify-content: space-between;
    color: #8995a2;
    font-size: 13px;
    margin-top: 10px;
}

button {
    border: none;
    border-radius: 7px;
    padding: 13px 20px;
    font-size: 15px;
    font-weight: bold;
    cursor: pointer;
    width: 100%;
    margin-top: 20px;
}

.apply {
    background: #168f7e;
    color: white;
}

.apply:active {
    background: #107264;
}

.status {
    text-align: center;
    color: #25b9a2;
    min-height: 22px;
    margin-top: 15px;
    font-size: 14px;
}


.mode-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 15px;
}

.mode-row .label {
    margin: 0;
}

.mode-control {
    display: flex;
    align-items: center;
    gap: 12px;
}

.mode-toggle {
    position: relative;
    width: 58px;
    height: 32px;
    min-width: 58px;
    padding: 0;
    margin: 0;
    border-radius: 20px;
    background: #59636e;
    cursor: pointer;
}

.mode-toggle[aria-checked="true"] {
    background: #168f7e;
}

.mode-knob {
    position: absolute;
    top: 4px;
    left: 4px;
    width: 24px;
    height: 24px;
    border-radius: 50%;
    background: white;
    transition: transform 0.2s;
}

.mode-toggle[aria-checked="true"] .mode-knob {
    transform: translateX(26px);
}

.mode-state {
    min-width: 32px;
    font-weight: bold;
    color: #aab6c3;
}

.mode-state.on {
    color: #25b9a2;
}

.mode-state.off {
    color: #aab6c3;
}

.footer {
    text-align: center;
    color: #66717d;
    font-size: 12px;
    margin-top: 35px;
}
</style>
</head>

<body>

<div class="container">

<h1>DIGITAL CROSSOVER</h1>
<div class="subtitle">GDis DAC Audio Control</div>

<div class="card">
<div class="mode-row">
<div class="label">OUTPUT MODE</div>
<div class="mode-control">
<button type="button"
        class="mode-toggle"
        id="outputModeButton"
        role="switch"
        aria-checked="false"
        onclick="toggleOutputMode()">
    <span class="mode-knob"></span>
</button>
<span class="mode-state" id="outputModeValue">---</span>
</div>
</div>
<div class="status" id="outputModeStatus">Checking output mode...</div>
</div>

<div class="card">

<div class="label">CROSSOVER FREQUENCY</div>

<div class="value">
<span id="freqValue">---</span>
<span class="unit">Hz</span>
</div>

<input type="range"
       id="frequency"
       min="100"
       max="18000"
       step="100">

<div class="limits">
<span>100 Hz</span>
<span>18,000 Hz</span>
</div>

<button class="apply" onclick="applyFrequency()">
APPLY FREQUENCY
</button>

<div class="status" id="freqStatus"></div>

</div>


<div class="card">

<div class="label">TWEETER GAIN</div>

<div class="value">
<span id="gainValue">---</span>
<span class="unit">dB</span>
</div>

<input type="range"
       id="gain"
       min="-10"
       max="0"
       step="0.1">

<div class="limits">
<span>-10 dB</span>
<span>0 dB</span>
</div>

<div class="status" id="gainStatus">
Ready
</div>

</div>

<div class="card">

<button class="apply" id="saveButton" onclick="saveSettings()">
SAVE SETTINGS TO DISK
</button>

<div class="status" id="saveStatus">
Settings are not yet saved
</div>

</div>

<div class="footer">
Four-channel digital crossover
</div>

</div>

<script>

const freq = document.getElementById("frequency");
const gain = document.getElementById("gain");

let currentFrequency = 1000;
let gainTimer = null;
let currentOutputMode = true;
let outputModeBusy = false;

function displayOutputMode(enabled) {
    const button = document.getElementById("outputModeButton");
    const value = document.getElementById("outputModeValue");

    button.setAttribute("aria-checked", enabled ? "true" : "false");
    value.textContent = enabled ? "ON" : "OFF";
    value.className = "mode-state " + (enabled ? "on" : "off");
}

async function loadOutputMode() {
    const response = await fetch("/api/output-mode");
    if (!response.ok) throw new Error("Cannot read output mode");

    const data = await response.json();
    currentOutputMode = data.crossover_enabled;
    displayOutputMode(currentOutputMode);

    document.getElementById("outputModeStatus").textContent =
        currentOutputMode ? "Crossover output active" : "Direct DAC output active";
}

async function toggleOutputMode() {
    if (outputModeBusy) return;

    const enabled = !currentOutputMode;
    const description = enabled
        ? "Enable the four-channel crossover output?"
        : "Switch to direct DAC output?";

    if (!confirm(description + "\\n\\nPlayback will be interrupted briefly.")) {
        return;
    }

    outputModeBusy = true;

    const button = document.getElementById("outputModeButton");
    const status = document.getElementById("outputModeStatus");

    button.disabled = true;
    status.textContent = "Switching output mode...";

    try {
        const response = await fetch("/api/output-mode", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({enabled: enabled})
        });

        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Switch failed");

        currentOutputMode = data.crossover_enabled;
        displayOutputMode(currentOutputMode);
        status.textContent = data.message;

    } catch (error) {
        status.textContent = "Error: " + error.message;

    } finally {
        button.disabled = false;
        outputModeBusy = false;
    }
}

function displayFrequency() {
    document.getElementById("freqValue").textContent =
        Number(freq.value).toLocaleString("en-US");
}

function displayGain() {
    document.getElementById("gainValue").textContent =
        Number(gain.value).toFixed(1);
}

freq.addEventListener("input", displayFrequency);
gain.addEventListener("input", function() {
    displayGain();

    clearTimeout(gainTimer);

    gainTimer = setTimeout(applyGain, 250);
});


async function loadSettings() {
    const response = await fetch("/api/settings");

    if (!response.ok) {
        throw new Error("Cannot read settings");
    }

    const data = await response.json();

    currentFrequency = data.frequency;

    freq.value = data.frequency;
    gain.value = data.gain;

    displayFrequency();
    displayGain();
}


async function applyFrequency() {

    const value = Number(freq.value);

    if (value === currentFrequency) {
        document.getElementById("freqStatus").textContent =
            "Frequency unchanged";
        return;
    }

    if (!confirm(
        "Change crossover frequency to " + value +
        " Hz?\n\nThe crossover will restart briefly and playback may be interrupted."
    )) {
        freq.value = currentFrequency;
        displayFrequency();
        return;
    }

    const status = document.getElementById("freqStatus");

    status.textContent = "Applying frequency...";

    try {
        const response = await fetch("/api/frequency", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({frequency: value})
        });

        const data = await response.json();

        if (!response.ok) throw new Error(data.error);

        currentFrequency = value;
        status.textContent = "Frequency applied successfully";

    } catch (error) {
        status.textContent = "Error: " + error.message;
        freq.value = currentFrequency;
        displayFrequency();
    }
}


async function applyGain() {

    const value = Number(gain.value);

    const status = document.getElementById("gainStatus");

    status.textContent = "Applying gain...";

    try {
        const response = await fetch("/api/gain", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({gain: value})
        });

        const data = await response.json();

        if (!response.ok) throw new Error(data.error);

        status.textContent = "Gain applied live";

    } catch (error) {
        status.textContent = "Error: " + error.message;
    }
}


async function saveSettings() {

    const button = document.getElementById("saveButton");
    const status = document.getElementById("saveStatus");

    button.disabled = true;
    status.textContent = "Saving settings to disk...";

    try {
        const response = await fetch("/api/save", {
            method: "POST"
        });

        const data = await response.json();

        if (!response.ok) throw new Error(data.error);

        status.textContent = "Settings saved successfully";

    } catch (error) {
        status.textContent = "Save failed: " + error.message;

    } finally {
        button.disabled = false;
    }
}


loadOutputMode().catch(error => {
    document.getElementById("outputModeStatus").textContent =
        "Error: " + error.message;
});

loadSettings().catch(error => {
    alert("Cannot load crossover settings: " + error.message);
});

</script>

</body>
</html>
"""


# --------------------------------------------------
# API
# --------------------------------------------------

@app.route("/")
@require_auth
def index():
    return HTML


@app.route("/api/output-mode", methods=["GET"])
@require_auth
def get_output_mode():
    return jsonify({
        "crossover_enabled": current_crossover_enabled,
        "mode": "ON" if current_crossover_enabled else "OFF"
    })


@app.route("/api/output-mode", methods=["POST"])
@require_auth
def set_output_mode():
    global current_crossover_enabled

    data = request.get_json(silent=True) or {}
    enabled = data.get("enabled")

    if not isinstance(enabled, bool):
        return jsonify(error="Invalid output mode"), 400

    try:
        with renderer_lock:
            if enabled != current_crossover_enabled:
                switch_renderer_output(enabled)
                save_output_mode(enabled)
                current_crossover_enabled = enabled

        return jsonify(
            success=True,
            crossover_enabled=current_crossover_enabled,
            mode="ON" if current_crossover_enabled else "OFF",
            message=(
                "Crossover output enabled"
                if enabled else "Direct DAC output enabled"
            )
        )

    except Exception as error:
        return jsonify(error=str(error)), 500


@app.route("/api/settings")
@require_auth
def settings():

    frequency, gain = read_settings()

    return jsonify({
        "frequency": frequency,
        "gain": gain
    })


@app.route("/api/frequency", methods=["POST"])
@require_auth
def set_frequency():

    data = request.get_json(silent=True) or {}

    try:
        value = int(data["frequency"])
    except (KeyError, ValueError, TypeError):
        return jsonify(error="Invalid frequency"), 400

    if value < 100 or value > 18000 or value % 100 != 0:
        return jsonify(error="Frequency must be 100-18000 Hz in steps of 100"), 400

    try:
        atomic_write(FREQ_FILE, value)

        result = subprocess.run(
            [SERVICE, "restart"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15
        )

        if result.returncode != 0:
            return jsonify(
                error="Frequency saved, but crossover restart failed"
            ), 500

        return jsonify(
            success=True,
            frequency=value
        )

    except Exception as error:
        return jsonify(error=str(error)), 500


@app.route("/api/save", methods=["POST"])
@require_auth
def save_settings():

    try:
        result = subprocess.run(
            ["sudo", "-n", "filetool.sh", "-b"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120
        )

        if result.returncode != 0:
            error = (result.stderr or result.stdout or "Backup failed").strip()
            return jsonify(error=error), 500

        return jsonify(success=True, message="Backup completed successfully")

    except subprocess.TimeoutExpired:
        return jsonify(error="Backup timed out"), 504

    except Exception as error:
        return jsonify(error=str(error)), 500


@app.route("/api/gain", methods=["POST"])
@require_auth
def set_gain():

    data = request.get_json(silent=True) or {}

    try:
        value = float(data["gain"])
    except (KeyError, ValueError, TypeError):
        return jsonify(error="Invalid gain"), 400

    if not (-10 <= value <= 0):
        return jsonify(error="Gain must be between -10 and 0 dB"), 400

    if not re.fullmatch(r"-?\d+(\.\d+)?", str(data["gain"])):
        return jsonify(error="Invalid gain format"), 400

    value = round(value, 1)

    try:
        atomic_write(GAIN_FILE, f"{value:.1f}")

        return jsonify(
            success=True,
            gain=value
        )

    except Exception as error:
        return jsonify(error=str(error)), 500


# --------------------------------------------------
# Start server
# --------------------------------------------------

if __name__ == "__main__":

    # Apply the saved direct-DAC mode after bootlocal has started
    # all three renderer processes.
    if not current_crossover_enabled:
        try:
            switch_renderer_output(False)
        except Exception as error:
            print("Could not restore saved output mode:", error)
            current_crossover_enabled = True

    app.run(
        host="0.0.0.0",
        port=5001,
        debug=False,
        threaded=True
    )
