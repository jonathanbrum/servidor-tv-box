#!/usr/bin/env python3
"""
TV Box Monitor API — Gerenciador de Tarefas Ultraleve + Tomadinha Tuya
Porta padrão: 1888 (ou via MONITOR_PORT)
Dependências: Apenas biblioteca padrão do Python 3 (zero pip install).
Hardware alvo: Allwinner H313 ARM64, 1 GB DDR3 RAM.
"""

import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("MONITOR_PORT", "1888"))

CONFIG_CANDIDATES = [
    os.environ.get("TUYA_CONFIG_PATH", ""),
    "/etc/tvbox-monitor/tuya.json",
    os.path.join(BASE_DIR, "tuya-config.json"),
]


def get_active_tuya_config_path():
    """Retorna o caminho ativo para leitura/escrita da config Tuya."""
    for path in CONFIG_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    if os.path.isdir("/etc/tvbox-monitor"):
        return "/etc/tvbox-monitor/tuya.json"
    return os.path.join(BASE_DIR, "tuya-config.json")


def load_tuya_config():
    """Carrega configuração da Tuya sem credenciais hardcoded no código."""
    for path in CONFIG_CANDIDATES:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception as exc:
                print(f"[Tuya] Falha ao ler {path}: {exc}")
    return {"enabled": False}


def save_tuya_config(new_fields):
    """Atualiza apenas campos permitidos da configuração Tuya preservando segredos."""
    path = get_active_tuya_config_path()
    current = load_tuya_config()
    if "enabled" not in current:
        current["enabled"] = True

    allowed_casts = {
        "homeId": str,
        "deviceId": str,
        "deviceName": str,
        "kwhPrice": lambda v: max(0.0, float(v)),
        "enableWattLock": bool,
        "safeMaxWatts": lambda v: max(0.0, float(v)),
        "autoCutOnPoweroff": bool,
        "delayAfterShutdownSec": lambda v: max(30, min(600, int(v))),
    }
    for key, caster in allowed_casts.items():
        if key in new_fields and new_fields[key] is not None:
            current[key] = caster(new_fields[key])

    if not str(current.get("deviceId", "")).strip():
        current["deviceId"] = ""
        current["deviceName"] = "Tomadinha"

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2, ensure_ascii=False)
        f.write("\n")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return current


def default_cooling_config():
    return {
        "enabled": False,
        "deviceId": "",
        "deviceName": "Cooler TV Box",
        "switchCode": "switch_1",
        "onTempC": 62.0,
        "offTempC": 52.0,
        "minRunSec": 120,
        "pollIntervalSec": 15,
    }


def load_cooling_config():
    cfg = load_tuya_config()
    raw = cfg.get("cooling")
    merged = default_cooling_config()
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def save_cooling_config(new_fields):
    """Atualiza bloco 'cooling' dentro de tuya.json preservando credenciais e tomada principal."""
    path = get_active_tuya_config_path()
    current = load_tuya_config()
    if "enabled" not in current:
        current["enabled"] = True

    cooling = default_cooling_config()
    if isinstance(current.get("cooling"), dict):
        cooling.update(current["cooling"])

    allowed_casts = {
        "enabled": bool,
        "deviceId": lambda v: str(v).strip(),
        "deviceName": lambda v: str(v).strip() or "Cooler TV Box",
        "switchCode": lambda v: str(v).strip() or "switch_1",
        "onTempC": lambda v: round(max(35.0, min(90.0, float(v))), 1),
        "offTempC": lambda v: round(max(25.0, min(85.0, float(v))), 1),
        "minRunSec": lambda v: max(15, min(3600, int(v))),
        "pollIntervalSec": lambda v: max(5, min(120, int(v))),
    }
    for key, caster in allowed_casts.items():
        if key in new_fields and new_fields[key] is not None:
            cooling[key] = caster(new_fields[key])

    main_dev = str(current.get("deviceId", "")).strip()
    if cooling["deviceId"] and main_dev and cooling["deviceId"] == main_dev:
        raise ValueError(
            "A tomada do cooler não pode ser a mesma tomada principal da TV Box "
            "(isso cortaria a energia do próprio servidor). Selecione a segunda tomadinha!"
        )

    if cooling["offTempC"] > cooling["onTempC"] - 2.0:
        cooling["offTempC"] = round(max(25.0, cooling["onTempC"] - 2.0), 1)

    current["cooling"] = cooling

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2, ensure_ascii=False)
        f.write("\n")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return cooling


class TuyaRestClient:
    """Cliente leve: prioriza a Central IoT local (:1889) com fallback para Tuya Cloud API v1.0."""

    def __init__(self):
        self._lock = threading.Lock()
        self._token = None
        self._token_expires = 0.0
        self._cached_status = None
        self._cached_at = 0.0
        self._iot_hub_url = os.environ.get("IOT_HUB_URL", "http://127.0.0.1:1889").rstrip("/")

    def _iot_hub_req(self, method, path, body=None, timeout=5.0):
        """Consulta a Central IoT local (http://127.0.0.1:1889)."""
        if not self._iot_hub_url:
            return None
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(
            self._iot_hub_url + path,
            data=data,
            headers=headers,
            method=method.upper(),
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _sign_headers(self, cfg, method, path, body_str="", token=""):
        access_id = str(cfg.get("accessId", "")).strip()
        access_secret = str(cfg.get("accessSecret", "")).strip()
        t = str(int(time.time() * 1000))
        content_hash = hashlib.sha256(body_str.encode("utf-8")).hexdigest()
        string_to_sign = "\n".join([method.upper(), content_hash, "", path])
        sign_str = access_id + token + t + string_to_sign
        sign = hmac.new(
            access_secret.encode("utf-8"),
            sign_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest().upper()

        headers = {
            "client_id": access_id,
            "sign": sign,
            "t": t,
            "sign_method": "HMAC-SHA256",
            "Content-Type": "application/json",
        }
        if token:
            headers["access_token"] = token
        return headers

    def _raw_request(self, cfg, method, path, body=None, token=""):
        base_url = str(cfg.get("baseUrl", "https://openapi.tuyaus.com")).rstrip("/")
        body_str = json.dumps(body) if body is not None else ""
        headers = self._sign_headers(cfg, method, path, body_str, token)
        req = urllib.request.Request(
            base_url + path,
            data=body_str.encode("utf-8") if body is not None else None,
            headers=headers,
            method=method.upper(),
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get_token(self, cfg):
        now = time.time()
        if self._token and now < self._token_expires - 60:
            return self._token
        res = self._raw_request(cfg, "GET", "/v1.0/token?grant_type=1")
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Erro ao obter token Tuya")
        result = res["result"]
        self._token = result["access_token"]
        self._token_expires = now + int(result.get("expire_time", 3600))
        return self._token

    def request(self, method, path, body=None):
        cfg = load_tuya_config()
        if not cfg.get("enabled") or not cfg.get("accessId") or not cfg.get("accessSecret"):
            return {"success": False, "msg": "Tuya não configurada"}
        with self._lock:
            token = self._get_token(cfg)
            res = self._raw_request(cfg, method, path, body=body, token=token)
            if not res.get("success") and res.get("code") == 1010:
                self._token = None
                token = self._get_token(cfg)
                res = self._raw_request(cfg, method, path, body=body, token=token)
            return res

    def _config_meta(self, cfg):
        return {
            "homeId": str(cfg.get("homeId", "305545691") or "305545691"),
            "kwhPrice": float(cfg.get("kwhPrice", 0.92)),
            "enableWattLock": bool(cfg.get("enableWattLock", True)),
            "safeMaxWatts": float(cfg.get("safeMaxWatts", 2.0)),
            "autoCutOnPoweroff": bool(cfg.get("autoCutOnPoweroff", True)),
            "delayAfterShutdownSec": int(cfg.get("delayAfterShutdownSec", 90)),
        }

    def get_plug_status(self, force=False):
        cfg = load_tuya_config()
        meta = self._config_meta(cfg)
        device_id = str(cfg.get("deviceId", "")).strip()
        if not cfg.get("enabled") or not device_id:
            return {
                "configured": False,
                "deviceName": cfg.get("deviceName", "Tomadinha"),
                **meta,
            }

        now = time.time()
        if not force and self._cached_status and (now - self._cached_at) < 5.0:
            return {**self._cached_status, **meta}

        # 1) Tenta primeiro via Central IoT local (100% LAN, nunca expira)
        try:
            q = "?force=1" if force else ""
            hub_res = self._iot_hub_req("GET", f"/api/devices/{device_id}/status{q}")
            st = (hub_res or {}).get("status") or {}
            if st.get("online"):
                power_w = round(float(st.get("powerW", 0.0)), 1)
                voltage_v = round(float(st.get("voltageV", 0.0)), 1)
                current_ma = int(st.get("currentMa", 0))
                kwh_total = round(float(st.get("kwhTotal", 0.0)), 2)
                kwh_price = meta["kwhPrice"]
                monthly_est_kwh = round((power_w * 24 * 30) / 1000.0, 2)
                monthly_est_brl = round(monthly_est_kwh * kwh_price, 2)
                data = {
                    "configured": True,
                    "online": True,
                    "source": "iot-hub-local",
                    "deviceId": device_id,
                    "deviceName": cfg.get("deviceName", "Tomadinha"),
                    "isOn": bool(st.get("isOn", False)),
                    "hasWattmeter": bool(st.get("hasWattmeter", False)),
                    "powerW": power_w,
                    "voltageV": voltage_v,
                    "currentMa": current_ma,
                    "kwhTotal": kwh_total,
                    "countdownSec": int(st.get("countdownSec", 0)),
                    "relayStatus": "last",
                    "fault": 0,
                    "monthlyEstKwh": monthly_est_kwh,
                    "monthlyEstBrl": monthly_est_brl,
                    "updatedAt": int(now),
                    **meta,
                }
                self._cached_status = data
                self._cached_at = now
                return data
        except Exception:
            pass

        # 2) Fallback: Tuya Cloud API
        if not cfg.get("accessId"):
            return {
                "configured": True,
                "online": False,
                "deviceId": device_id,
                "deviceName": cfg.get("deviceName", "Tomadinha"),
                "error": "Dispositivo offline na Central IoT local",
                **meta,
            }

        try:
            res = self.request("GET", f"/v1.0/devices/{device_id}/status")
            if not res.get("success"):
                raise RuntimeError(res.get("msg") or "Falha ao consultar Tuya")
            dps = {item["code"]: item["value"] for item in res.get("result", [])}
            power_w = round(float(dps.get("cur_power", 0)) / 10.0, 1)
            voltage_v = round(float(dps.get("cur_voltage", 0)) / 10.0, 1)
            current_ma = int(dps.get("cur_current", 0))
            kwh_total = round(float(dps.get("add_ele", 0)) / 100.0, 2)
            kwh_price = meta["kwhPrice"]
            monthly_est_kwh = round((power_w * 24 * 30) / 1000.0, 2)
            monthly_est_brl = round(monthly_est_kwh * kwh_price, 2)

            data = {
                "configured": True,
                "online": True,
                "source": "tuya-cloud",
                "deviceId": device_id,
                "deviceName": cfg.get("deviceName", "Tomadinha"),
                "isOn": bool(dps.get("switch_1", dps.get("switch", False))),
                "hasWattmeter": "cur_power" in dps,
                "powerW": power_w,
                "voltageV": voltage_v,
                "currentMa": current_ma,
                "kwhTotal": kwh_total,
                "countdownSec": int(dps.get("countdown_1", 0)),
                "relayStatus": dps.get("relay_status", "last"),
                "fault": int(dps.get("fault", 0)),
                "monthlyEstKwh": monthly_est_kwh,
                "monthlyEstBrl": monthly_est_brl,
                "updatedAt": int(now),
                **meta,
            }
            self._cached_status = data
            self._cached_at = now
            return data
        except Exception as exc:
            return {
                "configured": True,
                "online": False,
                "deviceId": device_id,
                "deviceName": cfg.get("deviceName", "Tomadinha"),
                "error": str(exc),
                **meta,
            }

    def list_home_devices(self):
        # 1) Tenta primeiro via Central IoT local
        try:
            hub_res = self._iot_hub_req("GET", "/api/devices")
            hub_devs = (hub_res or {}).get("devices") or []
            if hub_devs:
                out = []
                for d in hub_devs:
                    st = d.get("status") or {}
                    has_watt = bool(st.get("hasWattmeter", False))
                    out.append(
                        {
                            "id": d.get("id", ""),
                            "name": d.get("name", ""),
                            "category": (d.get("config") or {}).get("category", d.get("driver", "")),
                            "online": bool(st.get("online", False)),
                            "isOn": bool(st.get("isOn", False)),
                            "switchCode": "switch_1",
                            "hasWattmeter": has_watt,
                            "powerW": st.get("powerW") if has_watt else None,
                            "voltageV": st.get("voltageV") if has_watt else None,
                        }
                    )
                return out
        except Exception:
            pass

        cfg = load_tuya_config()
        home_id = str(cfg.get("homeId", "305545691") or "305545691").strip()
        res = self.request("GET", f"/v1.0/homes/{home_id}/devices")
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Falha ao listar dispositivos Tuya")
        devices = []
        for d in res.get("result", []) or []:
            status_list = d.get("status") or []
            dps = {item["code"]: item["value"] for item in status_list if isinstance(item, dict) and "code" in item}
            switch_val = False
            switch_code = "switch_1"
            for code in ("switch_1", "switch"):
                if code in dps:
                    switch_val = bool(dps[code])
                    switch_code = code
                    break
            has_watt = "cur_power" in dps
            devices.append(
                {
                    "id": d.get("id", ""),
                    "name": d.get("name", ""),
                    "category": d.get("category", ""),
                    "online": bool(d.get("online", False)),
                    "isOn": switch_val,
                    "switchCode": switch_code,
                    "hasWattmeter": has_watt,
                    "powerW": round(float(dps.get("cur_power", 0)) / 10.0, 1) if has_watt else None,
                    "voltageV": round(float(dps.get("cur_voltage", 0)) / 10.0, 1) if "cur_voltage" in dps else None,
                }
            )
        return devices

    def invalidate_cache(self):
        self._cached_status = None
        self._cached_at = 0.0

    def get_device_switch_status(self, device_id):
        """Consulta estado (online, isOn, switchCode, powerW) priorizando a Central IoT local."""
        device_id = str(device_id or "").strip()
        if not device_id:
            raise RuntimeError("deviceId não configurado")

        try:
            hub_res = self._iot_hub_req("GET", f"/api/devices/{device_id}/status")
            st = (hub_res or {}).get("status") or {}
            if st.get("online"):
                has_watt = bool(st.get("hasWattmeter", False))
                return {
                    "online": True,
                    "isOn": bool(st.get("isOn", False)),
                    "switchCode": "switch_1",
                    "hasWattmeter": has_watt,
                    "powerW": st.get("powerW") if has_watt else None,
                }
        except Exception:
            pass

        res = self.request("GET", f"/v1.0/devices/{device_id}/status")
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Falha ao consultar dispositivo Tuya")
        dps = {item["code"]: item["value"] for item in res.get("result", [])}
        switch_code = "switch_1"
        is_on = False
        for code in ("switch_1", "switch"):
            if code in dps:
                switch_code = code
                is_on = bool(dps[code])
                break
        has_watt = "cur_power" in dps
        return {
            "online": True,
            "isOn": is_on,
            "switchCode": switch_code,
            "hasWattmeter": has_watt,
            "powerW": round(float(dps.get("cur_power", 0)) / 10.0, 1) if has_watt else None,
        }

    def send_commands(self, commands, device_id=None):
        cfg = load_tuya_config()
        target_id = str(device_id or cfg.get("deviceId", "")).strip()
        if not target_id:
            raise RuntimeError("deviceId não configurado")

        # 1) Tenta primeiro via Central IoT local
        try:
            hub_res = self._iot_hub_req(
                "POST",
                f"/api/devices/{target_id}/set",
                body={"commands": commands},
            )
            if hub_res and hub_res.get("ok"):
                if not device_id or target_id == str(cfg.get("deviceId", "")).strip():
                    self._cached_at = 0.0
                return {"success": True, "source": "iot-hub-local", "result": hub_res}
        except Exception:
            pass

        res = self.request(
            "POST",
            f"/v1.0/devices/{target_id}/commands",
            body={"commands": commands},
        )
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Falha ao enviar comando Tuya")
        if not device_id or target_id == str(cfg.get("deviceId", "")).strip():
            self._cached_at = 0.0
        return res


tuya_client = TuyaRestClient()


class SystemCollector:
    """Coleta métricas reais do Linux via /proc, /sys e comandos leves."""

    def __init__(self):
        self._lock = threading.Lock()
        self._prev_cpu = None
        self._prev_net = None
        self._prev_net_time = 0.0
        self._proc_cache = None
        self._proc_cache_at = 0.0

    def _read_first(self, path, default=""):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return default

    def _cpu_metrics(self):
        lines = self._read_first("/proc/stat").splitlines()
        cur = {}
        for line in lines:
            if not line.startswith("cpu"):
                continue
            parts = line.split()
            name = parts[0]
            vals = [int(x) for x in parts[1:8]]
            while len(vals) < 7:
                vals.append(0)
            idle = vals[3] + vals[4]
            total = sum(vals)
            cur[name] = (idle, total)

        total_pct = 0.0
        cores_pct = []
        if self._prev_cpu:
            for name, (idle, total) in cur.items():
                p_idle, p_total = self._prev_cpu.get(name, (idle, total))
                d_total = max(1, total - p_total)
                d_idle = max(0, idle - p_idle)
                pct = round(100.0 * (d_total - d_idle) / d_total, 1)
                if name == "cpu":
                    total_pct = pct
                else:
                    cores_pct.append(pct)
        self._prev_cpu = cur

        temp_raw = self._read_first("/sys/class/thermal/thermal_zone0/temp", "0")
        try:
            temp_c = round(int(temp_raw) / (1000.0 if int(temp_raw) > 200 else 1.0), 1)
        except Exception:
            temp_c = 0.0

        freq_raw = self._read_first("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "0")
        try:
            freq_mhz = round(int(freq_raw) / 1000.0, 0)
        except Exception:
            freq_mhz = 0

        load_parts = self._read_first("/proc/loadavg", "0 0 0").split()[:3]
        uptime_raw = self._read_first("/proc/uptime", "0").split()[0]

        return {
            "percent": total_pct,
            "cores": cores_pct,
            "tempC": temp_c,
            "freqMhz": int(freq_mhz),
            "loadAvg": [float(x) for x in load_parts] if len(load_parts) == 3 else [0, 0, 0],
            "uptimeSec": int(float(uptime_raw)),
        }

    def _memory_metrics(self):
        info = {}
        for line in self._read_first("/proc/meminfo").splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            num = int(v.strip().split()[0]) * 1024
            info[k.strip()] = num

        ram_total = info.get("MemTotal", 0)
        ram_avail = info.get("MemAvailable", info.get("MemFree", 0))
        ram_used = max(0, ram_total - ram_avail)

        zram_total = 0
        zram_used = 0
        swapfile_total = 0
        swapfile_used = 0
        try:
            out = subprocess.check_output(
                ["swapon", "--show=NAME,TYPE,SIZE,USED", "--bytes", "--noheadings"],
                text=True,
                timeout=2,
            )
            for line in out.splitlines():
                cols = line.split()
                if len(cols) < 4:
                    continue
                name, _, size_b, used_b = cols[0], cols[1], int(cols[2]), int(cols[3])
                if "zram" in name:
                    zram_total += size_b
                    zram_used += used_b
                else:
                    swapfile_total += size_b
                    swapfile_used += used_b
        except Exception:
            swapfile_total = info.get("SwapTotal", 0)
            swapfile_used = max(0, swapfile_total - info.get("SwapFree", 0))

        return {
            "ramTotal": ram_total,
            "ramUsed": ram_used,
            "ramCached": info.get("Cached", 0) + info.get("Buffers", 0),
            "ramPercent": round(100.0 * ram_used / ram_total, 1) if ram_total else 0.0,
            "zramTotal": zram_total,
            "zramUsed": zram_used,
            "swapTotal": swapfile_total,
            "swapUsed": swapfile_used,
        }

    def _disk_metrics(self):
        disks = []
        seen_devs = set()
        try:
            out = subprocess.check_output(
                ["df", "-B1", "-P", "-T"],
                text=True,
                timeout=2,
            )
            for line in out.splitlines()[1:]:
                cols = line.split()
                if len(cols) < 7:
                    continue
                dev, fstype, total, used, avail, pct, mount = (
                    cols[0],
                    cols[1],
                    int(cols[2]),
                    int(cols[3]),
                    int(cols[4]),
                    cols[5],
                    cols[6],
                )
                if fstype in ("tmpfs", "devtmpfs", "overlay", "squashfs", "udev"):
                    continue
                if not dev.startswith("/dev/"):
                    continue
                if mount == "/boot" or dev in seen_devs:
                    continue
                seen_devs.add(dev)
                label = "Sistema (MicroSD)" if mount == "/" else f"Externo ({mount})"
                disks.append(
                    {
                        "device": dev,
                        "fstype": fstype,
                        "mount": mount,
                        "label": label,
                        "total": total,
                        "used": used,
                        "avail": avail,
                        "percent": float(pct.rstrip("%") or 0),
                    }
                )
        except Exception:
            pass
        return disks

    def _net_metrics(self):
        now = time.time()
        rx_total = 0
        tx_total = 0
        iface_name = "end0"
        for line in self._read_first("/proc/net/dev").splitlines()[2:]:
            if ":" not in line:
                continue
            iface, rest = line.split(":", 1)
            iface = iface.strip()
            if iface == "lo" or iface.startswith(("veth", "br-", "docker")):
                continue
            cols = rest.split()
            if len(cols) < 9:
                continue
            rx_bytes = int(cols[0])
            tx_bytes = int(cols[8])
            if iface.startswith(("end", "eth", "enp", "wlan")):
                iface_name = iface
                rx_total += rx_bytes
                tx_total += tx_bytes

        rx_bps = 0.0
        tx_bps = 0.0
        if self._prev_net is not None and now > self._prev_net_time:
            dt = now - self._prev_net_time
            p_rx, p_tx = self._prev_net
            rx_bps = max(0.0, (rx_total - p_rx) / dt)
            tx_bps = max(0.0, (tx_total - p_tx) / dt)

        self._prev_net = (rx_total, tx_total)
        self._prev_net_time = now
        return {
            "iface": iface_name,
            "rxBps": round(rx_bps, 1),
            "txBps": round(tx_bps, 1),
            "rxTotal": rx_total,
            "txTotal": tx_total,
        }

    def collect_fast(self):
        with self._lock:
            return {
                "hostname": socket.gethostname(),
                "arch": os.uname().machine if hasattr(os, "uname") else "aarch64",
                "timestamp": int(time.time()),
                "cpu": self._cpu_metrics(),
                "memory": self._memory_metrics(),
                "disks": self._disk_metrics(),
                "network": self._net_metrics(),
            }

    def collect_processes(self):
        now = time.time()
        if self._proc_cache and (now - self._proc_cache_at) < 10.0:
            return self._proc_cache

        if not hasattr(self, "_proc_lock"):
            self._proc_lock = threading.Lock()

        with self._proc_lock:
            now = time.time()
            if self._proc_cache and (now - self._proc_cache_at) < 10.0:
                return self._proc_cache

            containers = []
            try:
                out = subprocess.check_output(
                    ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
                    text=True,
                    timeout=8,
                )
                for line in out.splitlines():
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    containers.append(
                        {
                            "name": item.get("Name", ""),
                            "cpu": item.get("CPUPerc", "0%"),
                            "memUsage": item.get("MemUsage", ""),
                            "memPerc": item.get("MemPerc", "0%"),
                            "netIO": item.get("NetIO", ""),
                            "pids": item.get("PIDs", "0"),
                        }
                    )
            except Exception:
                pass

            processes = []
            try:
                out = subprocess.check_output(
                    ["ps", "-eo", "pid,comm,%cpu,%mem,rss", "--sort=-rss"],
                    text=True,
                    timeout=3,
                )
                for line in out.splitlines()[1:18]:
                    cols = line.split()
                    if len(cols) < 5:
                        continue
                    processes.append(
                        {
                            "pid": int(cols[0]),
                            "name": cols[1],
                            "cpuPerc": float(cols[2]),
                            "memPerc": float(cols[3]),
                            "rssBytes": int(cols[4]) * 1024,
                        }
                    )
            except Exception:
                pass

            result = {"containers": containers, "processes": processes, "timestamp": int(now)}
            self._proc_cache = result
            self._proc_cache_at = now
            return result


collector = SystemCollector()


class ShutdownScheduler:
    """Agenda desligamento seguro: Linux poweroff + countdown na Tomadinha."""

    def __init__(self):
        self._lock = threading.Lock()
        self._timer = None
        self._state = {
            "scheduled": False,
            "targetTs": 0,
            "minutes": 0,
            "cutPower": True,
            "delayAfterShutdownSec": 90,
            "mode": "tvbox",
            "statusText": "",
        }

    def status(self):
        with self._lock:
            copy = dict(self._state)
            if copy["scheduled"]:
                copy["remainingSec"] = max(0, int(copy["targetTs"] - time.time()))
            else:
                copy["remainingSec"] = 0
            return copy

    def schedule(self, minutes, cut_power=True, delay_sec=90, mode="tvbox"):
        minutes = max(1, min(1440, int(minutes)))
        delay_sec = max(45, min(300, int(delay_sec)))

        if mode == "plug_only":
            # Desliga apenas outro equipamento plugado na tomada usando o timer interno da tomada
            tuya_client.send_commands([{"code": "countdown_1", "value": minutes * 60}])
            return {
                "scheduled": False,
                "mode": "plug_only",
                "message": f"Timer interno da tomada definido para {minutes} min.",
            }

        with self._lock:
            if self._timer:
                self._timer.cancel()
            target_ts = time.time() + (minutes * 60)
            self._state = {
                "scheduled": True,
                "targetTs": target_ts,
                "minutes": minutes,
                "cutPower": bool(cut_power),
                "delayAfterShutdownSec": delay_sec,
                "mode": "tvbox",
                "statusText": f"Desligamento seguro da TV Box em {minutes} min",
            }
            self._timer = threading.Timer(minutes * 60, self._execute_shutdown)
            self._timer.daemon = True
            self._timer.start()
            return self.status()

    def cancel(self):
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._state["scheduled"] = False
            self._state["targetTs"] = 0
            self._state["statusText"] = "Agendamento cancelado"
            return self.status()

    def _execute_shutdown(self):
        with self._lock:
            cut_power = self._state.get("cutPower", True)
            delay_sec = self._state.get("delayAfterShutdownSec", 90)
            self._state["scheduled"] = False
            self._state["statusText"] = "Executando desligamento seguro..."

        if cut_power:
            try:
                tuya_client.send_commands([{"code": "countdown_1", "value": delay_sec}])
                print(f"[Shutdown] Tomadinha armada para cortar energia em {delay_sec}s")
            except Exception as exc:
                print(f"[Shutdown] Aviso: falha ao armar countdown na Tomadinha: {exc}")

        try:
            subprocess.run(["sync"], timeout=5, check=False)
            subprocess.Popen(["poweroff"])
        except Exception as exc:
            print(f"[Shutdown] Falha ao executar poweroff: {exc}")


scheduler = ShutdownScheduler()


class CoolingController:
    """Termostato inteligente: controla uma segunda tomada Tuya para o cooler por temperatura do SoC."""

    def __init__(self):
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._is_on = None
        self._online = False
        self._power_w = None
        self._switch_code = "switch_1"
        self._last_temp_c = 0.0
        self._turned_on_at = 0.0
        self._last_sync_at = 0.0
        self._last_action = "Aguardando configuração"
        self._last_action_at = 0
        self._last_error = ""
        self._history = []
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _read_soc_temp(self):
        try:
            with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as f:
                raw = int(f.read().strip())
            return round(raw / (1000.0 if raw > 200 else 1.0), 1)
        except Exception:
            return 0.0

    def _record_event(self, event, temp_c):
        self._history.insert(
            0,
            {
                "ts": int(time.time()),
                "event": event,
                "tempC": temp_c,
            },
        )
        if len(self._history) > 20:
            self._history = self._history[:20]

    def sync_device(self, force=False):
        cfg = load_cooling_config()
        dev_id = cfg.get("deviceId", "")
        if not dev_id:
            with self._lock:
                self._online = False
                self._is_on = None
                self._power_w = None
                self._last_error = ""
            return
        now = time.time()
        if not force and self._last_sync_at and (now - self._last_sync_at) < 30.0:
            return
        try:
            st = tuya_client.get_device_switch_status(dev_id)
            with self._lock:
                self._online = st["online"]
                self._is_on = st["isOn"]
                self._switch_code = st["switchCode"]
                self._power_w = st["powerW"]
                self._last_sync_at = now
                self._last_error = ""
                if self._is_on and self._turned_on_at == 0.0:
                    self._turned_on_at = now
        except Exception as exc:
            with self._lock:
                self._online = False
                self._last_error = str(exc)

    def evaluate(self, force_sync=False):
        cfg = load_cooling_config()
        dev_id = cfg.get("deviceId", "")
        temp_c = self._read_soc_temp()

        with self._lock:
            self._last_temp_c = temp_c

        if not dev_id:
            with self._lock:
                self._last_action = "Selecione a tomada do cooler abaixo"
            return

        if force_sync or self._is_on is None or (time.time() - self._last_sync_at) > 60.0:
            self.sync_device(force=force_sync)

        if not cfg.get("enabled"):
            with self._lock:
                state_txt = "Ligado" if self._is_on else "Desligado"
                self._last_action = f"Modo Manual ({state_txt} · {temp_c}°C)"
            return

        on_temp = float(cfg.get("onTempC", 62.0))
        off_temp = float(cfg.get("offTempC", 52.0))
        min_run = int(cfg.get("minRunSec", 120))
        switch_code = self._switch_code or cfg.get("switchCode", "switch_1")
        now = time.time()

        try:
            if temp_c >= on_temp and not self._is_on:
                tuya_client.send_commands([{"code": switch_code, "value": True}], device_id=dev_id)
                with self._lock:
                    self._is_on = True
                    self._online = True
                    self._turned_on_at = now
                    self._last_sync_at = now
                    self._last_error = ""
                    self._last_action = f"Ligado automaticamente ({temp_c}°C ≥ {on_temp}°C)"
                    self._last_action_at = int(now)
                    self._record_event(f"🌀 Ligado (Auto · ≥ {on_temp}°C)", temp_c)
                print(f"[Cooling] {self._last_action}")
            elif temp_c <= off_temp and self._is_on:
                elapsed = now - self._turned_on_at
                if elapsed < min_run:
                    rem = int(min_run - elapsed)
                    with self._lock:
                        self._last_action = f"Resfriando ({temp_c}°C ≤ {off_temp}°C · cooldown {rem}s)"
                else:
                    tuya_client.send_commands([{"code": switch_code, "value": False}], device_id=dev_id)
                    with self._lock:
                        self._is_on = False
                        self._online = True
                        self._turned_on_at = 0.0
                        self._last_sync_at = now
                        self._last_error = ""
                        self._last_action = f"Standby automático ({temp_c}°C ≤ {off_temp}°C)"
                        self._last_action_at = int(now)
                        self._record_event(f"❄️ Standby (Auto · ≤ {off_temp}°C)", temp_c)
                    print(f"[Cooling] {self._last_action}")
            else:
                with self._lock:
                    if self._is_on:
                        self._last_action = f"Resfriando ({temp_c}°C · desliga em ≤ {off_temp}°C)"
                    else:
                        self._last_action = f"Standby silencioso ({temp_c}°C · liga em ≥ {on_temp}°C)"
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._last_action = f"Erro ao acionar tomada: {exc}"

    def manual_power(self, on):
        cfg = load_cooling_config()
        dev_id = cfg.get("deviceId", "")
        if not dev_id:
            raise RuntimeError("Nenhuma tomada configurada para o cooler.")
        if self._is_on is None:
            self.sync_device(force=True)
        switch_code = self._switch_code or cfg.get("switchCode", "switch_1")
        temp_c = self._read_soc_temp()
        tuya_client.send_commands([{"code": switch_code, "value": bool(on)}], device_id=dev_id)
        now = time.time()
        with self._lock:
            self._is_on = bool(on)
            self._online = True
            self._turned_on_at = now if on else 0.0
            self._last_sync_at = now
            self._last_error = ""
            self._last_temp_c = temp_c
            self._last_action = f"Manual: {'Ligado' if on else 'Desligado'} ({temp_c}°C)"
            self._last_action_at = int(now)
            self._record_event(f"👆 {'Ligado' if on else 'Desligado'} (Manual)", temp_c)
        return self.status()

    def trigger_check(self, force_sync=False):
        if force_sync:
            self._last_sync_at = 0.0
        self._wake.set()

    def _loop(self):
        time.sleep(3)
        while True:
            try:
                self.evaluate()
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            cfg = load_cooling_config()
            wait_sec = max(5, min(120, int(cfg.get("pollIntervalSec", 15))))
            self._wake.wait(timeout=wait_sec)
            self._wake.clear()

    def status(self, refresh=False):
        if refresh:
            self.sync_device(force=True)
        cfg = load_cooling_config()
        with self._lock:
            now = time.time()
            cooldown_rem = 0
            if self._is_on and self._turned_on_at > 0:
                cooldown_rem = max(0, int(int(cfg.get("minRunSec", 120)) - (now - self._turned_on_at)))
            return {
                "configured": bool(cfg.get("deviceId")),
                "enabled": bool(cfg.get("enabled", False)),
                "deviceId": cfg.get("deviceId", ""),
                "deviceName": cfg.get("deviceName", "Cooler TV Box"),
                "switchCode": self._switch_code or cfg.get("switchCode", "switch_1"),
                "onTempC": float(cfg.get("onTempC", 62.0)),
                "offTempC": float(cfg.get("offTempC", 52.0)),
                "minRunSec": int(cfg.get("minRunSec", 120)),
                "pollIntervalSec": int(cfg.get("pollIntervalSec", 15)),
                "online": self._online,
                "isOn": bool(self._is_on) if self._is_on is not None else False,
                "powerW": self._power_w,
                "tempC": self._last_temp_c or self._read_soc_temp(),
                "cooldownRemainingSec": cooldown_rem,
                "lastAction": self._last_action,
                "lastActionAt": self._last_action_at,
                "error": self._last_error,
                "history": list(self._history),
            }


cooling_ctrl = CoolingController()


def get_usb_disk_status():
    """Consulta estado do HD externo USB via hd-externo.sh e /dev/sda."""
    script = "/usr/local/bin/hd-externo.sh"
    has_script = os.path.isfile(script)
    status = "DISCONNECTED"
    if has_script:
        try:
            status = subprocess.check_output([script, "status"], text=True, timeout=3).strip() or "UNKNOWN"
        except Exception:
            status = "UNKNOWN"
    elif os.path.exists("/dev/sda"):
        status = "CONNECTED"
    return {
        "hasScript": has_script,
        "status": status,
        "devPresent": os.path.exists("/dev/sda"),
    }


# ============================================================================
# Wake-on-LAN (WoL) Manager — Senha Fixa, Sonda Online (Ping/ARP/TCP) & Magic Packet
# ============================================================================

WOL_CONFIG_CANDIDATES = [
    os.environ.get("WOL_CONFIG_PATH", ""),
    "/etc/tvbox-monitor/wol.json",
    os.path.join(BASE_DIR, "wol-config.json"),
]

DEFAULT_WOL_PIN = "0000000"

DEFAULT_WOL_DEVICES = [
    {
        "id": "main_pc",
        "name": "Meu PC Principal",
        "mac": "00:11:22:33:44:55",
        "ip": "192.168.1.200",
        "broadcast": "192.168.1.255",
        "port": 9,
        "icon": "🖥️",
        "notes": "Placa Ethernet Gigabit — Wake-on-LAN",
    }
]


def normalize_mac(mac_str):
    """Normaliza MAC para formato AA:BB:CC:DD:EE:FF e valida 12 hex digits."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", str(mac_str or "")).upper()
    if len(clean) != 12:
        raise ValueError(f"MAC Address inválido: {mac_str}")
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))


def get_active_wol_config_path():
    for path in WOL_CONFIG_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    if os.path.isdir("/etc/tvbox-monitor"):
        return "/etc/tvbox-monitor/wol.json"
    return os.path.join(BASE_DIR, "wol-config.json")


def _hash_wol_pin(pin_str):
    return hashlib.sha256(("tvbox_wol_salt::" + str(pin_str).strip()).encode("utf-8")).hexdigest()


def load_wol_config():
    for path in WOL_CONFIG_CANDIDATES:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    if "pinHash" not in data:
                        data["pinHash"] = _hash_wol_pin(data.get("pin", DEFAULT_WOL_PIN))
                    if not isinstance(data.get("devices"), list):
                        data["devices"] = list(DEFAULT_WOL_DEVICES)
                    return data
            except Exception as exc:
                print(f"[WoL] Falha ao ler {path}: {exc}")
    cfg = {
        "pinHash": _hash_wol_pin(DEFAULT_WOL_PIN),
        "devices": list(DEFAULT_WOL_DEVICES),
    }
    save_wol_config(cfg)
    return cfg


def save_wol_config(cfg):
    path = get_active_wol_config_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    to_save = {
        "pinHash": cfg.get("pinHash", _hash_wol_pin(DEFAULT_WOL_PIN)),
        "devices": cfg.get("devices", list(DEFAULT_WOL_DEVICES)),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_save, f, indent=2, ensure_ascii=False)
        f.write("\n")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return to_save


def verify_wol_pin(pin_candidate):
    if not pin_candidate:
        return False
    cfg = load_wol_config()
    expected = cfg.get("pinHash", _hash_wol_pin(DEFAULT_WOL_PIN))
    actual = _hash_wol_pin(str(pin_candidate).strip())
    return hmac.compare_digest(expected, actual)


def read_arp_neighbors():
    """Lê a tabela ARP/neighbors do Linux (ignora docker/br e deduplica por IP/MAC priorizando REACHABLE e cabo)."""
    state_rank = {
        "REACHABLE": 4,
        "DELAY": 3,
        "PROBE": 2,
        "STALE": 1,
    }
    by_key = {}
    try:
        out = subprocess.check_output(["ip", "-4", "neigh", "show"], text=True, timeout=2)
        for line in out.splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            ip = parts[0]
            dev = ""
            mac = ""
            state = parts[-1] if parts else ""
            for i, p in enumerate(parts):
                if p == "dev" and i + 1 < len(parts):
                    dev = parts[i + 1]
                elif p == "lladdr" and i + 1 < len(parts):
                    mac = parts[i + 1].upper()
            if dev.startswith("docker") or dev.startswith("br-") or dev.startswith("veth"):
                continue
            if mac:
                try:
                    mac = normalize_mac(mac)
                except Exception:
                    pass
                entry = {"ip": ip, "dev": dev, "mac": mac, "state": state}
                key = (ip, mac)
                existing = by_key.get(key)
                if not existing:
                    by_key[key] = entry
                else:
                    # Prefere estado melhor (REACHABLE > DELAY > PROBE > STALE) e, no empate, cabo (end0/eth0) sobre wlan0
                    new_score = (state_rank.get(state, 0), 1 if not dev.startswith("wlan") else 0)
                    old_score = (state_rank.get(existing["state"], 0), 1 if not existing["dev"].startswith("wlan") else 0)
                    if new_score > old_score:
                        by_key[key] = entry
    except Exception:
        pass

    def _ip_sort_key(item):
        try:
            return tuple(int(x) for x in item["ip"].split("."))
        except Exception:
            return (999, 999, 999, 999)

    return sorted(by_key.values(), key=_ip_sort_key)


def probe_host_online(ip, mac=""):
    norm_mac = ""
    if mac:
        try:
            norm_mac = normalize_mac(mac)
        except Exception:
            norm_mac = ""

    neighbors = read_arp_neighbors()
    target_ip = str(ip or "").strip()

    if norm_mac:
        for n in neighbors:
            if n["mac"] == norm_mac and n["state"] in ("REACHABLE", "DELAY", "PROBE"):
                if not target_ip:
                    target_ip = n["ip"]

    latency_ms = None
    method = None
    online = False

    if target_ip:
        try:
            t0 = time.time()
            res = subprocess.run(
                ["ping", "-c", "1", "-W", "1", target_ip],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.3,
            )
            if res.returncode == 0:
                online = True
                method = "ICMP Ping"
                m = re.search(r"time[=<]([\d\.]+)\s*ms", res.stdout)
                latency_ms = round(float(m.group(1)), 2) if m else round((time.time() - t0) * 1000, 1)
        except Exception:
            pass

        if not online:
            for port in (445, 135, 3389):
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.25)
                try:
                    t0 = time.time()
                    code = s.connect_ex((target_ip, port))
                    if code in (0, 111):
                        online = True
                        method = f"TCP :{port}"
                        latency_ms = round((time.time() - t0) * 1000, 1)
                        break
                except Exception:
                    pass
                finally:
                    try:
                        s.close()
                    except Exception:
                        pass

    neighbors = read_arp_neighbors()
    detected_ip = target_ip
    arp_state = "OFFLINE"

    for n in neighbors:
        match_ip = target_ip and n["ip"] == target_ip
        match_mac = norm_mac and n["mac"] == norm_mac
        if match_ip or match_mac:
            arp_state = n["state"]
            if match_mac and n["ip"]:
                detected_ip = n["ip"]
            if n["state"] == "REACHABLE" and not online:
                online = True
                method = "ARP Reachable"
            break

    return {
        "online": online,
        "ip": detected_ip,
        "mac": norm_mac,
        "method": method or ("ARP " + arp_state if online else "Sem resposta"),
        "latencyMs": latency_ms,
        "arpState": arp_state,
        "checkedAt": int(time.time()),
    }


def send_magic_packet(mac_address, broadcast_ip="255.255.255.255", port=9):
    norm_mac = normalize_mac(mac_address)
    mac_bytes = bytes.fromhex(norm_mac.replace(":", ""))
    magic = b"\xff" * 6 + mac_bytes * 16

    targets = {("255.255.255.255", int(port or 9)), ("192.168.1.255", int(port or 9))}
    if broadcast_ip:
        targets.add((str(broadcast_ip).strip(), int(port or 9)))
    targets.add(("192.168.1.255", 7))

    sent_to = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for host, p in targets:
            try:
                sock.sendto(magic, (host, p))
                sent_to.append(f"{host}:{p}")
            except Exception:
                pass
    finally:
        sock.close()

    return {
        "mac": norm_mac,
        "packetBytes": len(magic),
        "targets": sorted(sent_to),
        "sentAt": int(time.time()),
    }


class MonitorHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Wol-Pin")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def do_OPTIONS(self):
        self._send_json(204, {})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html", "/monitor"):
            html_path = os.path.join(BASE_DIR, "index.html")
            if not os.path.isfile(html_path):
                self._send_json(404, {"ok": False, "error": "index.html não encontrado"})
                return
            with open(html_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/monitor/metrics":
            qs = parse_qs(parsed.query)
            force_tuya = qs.get("refresh", ["0"])[0] == "1"
            payload = {
                "ok": True,
                "system": collector.collect_fast(),
                "tuya": tuya_client.get_plug_status(force=force_tuya),
                "cooling": cooling_ctrl.status(refresh=force_tuya),
                "shutdown": scheduler.status(),
            }
            self._send_json(200, payload)
            return

        if path == "/api/monitor/cooling":
            qs = parse_qs(parsed.query)
            force = qs.get("refresh", ["1"])[0] == "1"
            self._send_json(200, {"ok": True, "cooling": cooling_ctrl.status(refresh=force)})
            return

        if path == "/api/monitor/processes":
            self._send_json(200, {"ok": True, **collector.collect_processes()})
            return

        if path == "/api/monitor/tuya":
            qs = parse_qs(parsed.query)
            force = qs.get("refresh", ["1"])[0] == "1"
            self._send_json(200, {"ok": True, "tuya": tuya_client.get_plug_status(force=force)})
            return

        if path == "/api/monitor/tuya/devices":
            try:
                cfg = load_tuya_config()
                cooling_cfg = load_cooling_config()
                devices = tuya_client.list_home_devices()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "devices": devices,
                        "currentDeviceId": cfg.get("deviceId", ""),
                        "coolingDeviceId": cooling_cfg.get("deviceId", ""),
                    },
                )
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/monitor/usb":
            self._send_json(200, {"ok": True, "usb": get_usb_disk_status()})
            return

        if path == "/api/monitor/wol/status":
            qs = parse_qs(parsed.query)
            pin = self.headers.get("X-Wol-Pin", "") or qs.get("pin", [""])[0]
            if not verify_wol_pin(pin):
                self._send_json(401, {"ok": False, "locked": True, "error": "Senha incorreta ou ausente."})
                return
            cfg = load_wol_config()
            devices_out = []
            for dev in cfg.get("devices", []):
                probe = probe_host_online(dev.get("ip", ""), dev.get("mac", ""))
                item = dict(dev)
                item["status"] = probe
                if probe.get("ip") and probe["ip"] != item.get("ip"):
                    item["detectedIp"] = probe["ip"]
                devices_out.append(item)
            self._send_json(200, {"ok": True, "devices": devices_out})
            return

        if path == "/api/monitor/wol/scan":
            qs = parse_qs(parsed.query)
            pin = self.headers.get("X-Wol-Pin", "") or qs.get("pin", [""])[0]
            if not verify_wol_pin(pin):
                self._send_json(401, {"ok": False, "locked": True, "error": "Senha incorreta ou ausente."})
                return
            self._send_json(200, {"ok": True, "neighbors": read_arp_neighbors()})
            return

        self._send_json(404, {"ok": False, "error": "Rota não encontrada"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._read_body()
        except Exception:
            self._send_json(400, {"ok": False, "error": "JSON inválido"})
            return

        try:
            if path == "/api/monitor/tuya/config":
                save_tuya_config(body)
                tuya_client.invalidate_cache()
                self._send_json(200, {"ok": True, "tuya": tuya_client.get_plug_status(force=True)})
                return

            if path == "/api/monitor/cooling/config":
                try:
                    save_cooling_config(body)
                except ValueError as ve:
                    self._send_json(400, {"ok": False, "error": str(ve)})
                    return
                cooling_ctrl.trigger_check(force_sync=True)
                time.sleep(0.3)
                self._send_json(200, {"ok": True, "cooling": cooling_ctrl.status(refresh=True)})
                return

            if path == "/api/monitor/cooling/power":
                on = bool(body.get("on", True))
                st = cooling_ctrl.manual_power(on)
                self._send_json(200, {"ok": True, "cooling": st})
                return

            if path == "/api/monitor/tuya/power":
                on = bool(body.get("on", True))
                force = bool(body.get("force", False))
                cfg = load_tuya_config()
                if not on and not force and bool(cfg.get("enableWattLock", True)):
                    safe_max = float(cfg.get("safeMaxWatts", 2.0))
                    status = tuya_client.get_plug_status(force=True)
                    power_w = float(status.get("powerW", 0))
                    if status.get("online") and power_w > safe_max:
                        self._send_json(
                            409,
                            {
                                "ok": False,
                                "blockedByWattLock": True,
                                "powerW": power_w,
                                "safeMaxWatts": safe_max,
                                "error": (
                                    f"Trava de Segurança Tuya ativa: o consumo atual é {power_w} W "
                                    f"(acima do limite seguro de {safe_max} W). "
                                    "Desligue a TV Box primeiro ou use o Desligamento Seguro."
                                ),
                            },
                        )
                        return
                tuya_client.send_commands([{"code": "switch_1", "value": on}])
                self._send_json(200, {"ok": True, "tuya": tuya_client.get_plug_status(force=True)})
                return

            if path == "/api/monitor/tuya/countdown":
                sec = max(0, min(86400, int(body.get("seconds", 0))))
                tuya_client.send_commands([{"code": "countdown_1", "value": sec}])
                self._send_json(200, {"ok": True, "tuya": tuya_client.get_plug_status(force=True)})
                return

            if path == "/api/monitor/shutdown/hook":
                cfg = load_tuya_config()
                if not cfg.get("autoCutOnPoweroff", True) or not str(cfg.get("deviceId", "")).strip():
                    self._send_json(200, {"ok": True, "armed": False})
                    return
                delay_sec = max(30, min(600, int(cfg.get("delayAfterShutdownSec", 90))))
                tuya_client.send_commands([{"code": "countdown_1", "value": delay_sec}])
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "armed": True,
                        "delaySec": delay_sec,
                        "deviceName": cfg.get("deviceName", "Tomadinha"),
                    },
                )
                return

            if path == "/api/monitor/usb/action":
                action = str(body.get("action", "status")).strip()
                if action not in ("eject", "mount", "toggle", "status"):
                    self._send_json(400, {"ok": False, "error": "Ação USB inválida"})
                    return
                script = "/usr/local/bin/hd-externo.sh"
                if not os.path.isfile(script):
                    self._send_json(404, {"ok": False, "error": "Script hd-externo.sh não encontrado"})
                    return
                out = subprocess.check_output([script, action], stderr=subprocess.STDOUT, text=True, timeout=15)
                self._send_json(200, {"ok": True, "output": out.strip(), "usb": get_usb_disk_status()})
                return

            if path == "/api/monitor/shutdown/schedule":
                cfg = load_tuya_config()
                minutes = int(body.get("minutes", 15))
                cut_power = bool(body.get("cutPower", True))
                delay_sec = int(body.get("delayAfterShutdownSec", cfg.get("delayAfterShutdownSec", 90)))
                mode = str(body.get("mode", "tvbox"))
                res = scheduler.schedule(minutes, cut_power=cut_power, delay_sec=delay_sec, mode=mode)
                self._send_json(200, {"ok": True, "shutdown": res})
                return

            if path == "/api/monitor/shutdown/cancel":
                res = scheduler.cancel()
                self._send_json(200, {"ok": True, "shutdown": res})
                return

            if path == "/api/monitor/wol/auth":
                pin = str(body.get("pin", "") or self.headers.get("X-Wol-Pin", "")).strip()
                if not verify_wol_pin(pin):
                    self._send_json(401, {"ok": False, "locked": True, "error": "Senha incorreta!"})
                    return
                self._send_json(200, {"ok": True, "authenticated": True})
                return

            if path == "/api/monitor/wol/wake":
                pin = str(body.get("pin", "") or self.headers.get("X-Wol-Pin", "")).strip()
                if not verify_wol_pin(pin):
                    self._send_json(401, {"ok": False, "locked": True, "error": "Senha incorreta!"})
                    return
                cfg = load_wol_config()
                dev_id = str(body.get("id", "")).strip()
                mac = str(body.get("mac", "")).strip()
                broadcast = str(body.get("broadcast", "192.168.1.255")).strip()
                port = int(body.get("port", 9) or 9)
                target_dev = None
                for d in cfg.get("devices", []):
                    if (dev_id and d.get("id") == dev_id) or (mac and d.get("mac", "").upper() == mac.upper()):
                        target_dev = d
                        break
                if target_dev:
                    mac = target_dev.get("mac", mac)
                    broadcast = target_dev.get("broadcast", broadcast) or "192.168.1.255"
                    port = int(target_dev.get("port", port) or 9)
                if not mac:
                    self._send_json(400, {"ok": False, "error": "MAC Address não informado."})
                    return
                res = send_magic_packet(mac, broadcast_ip=broadcast, port=port)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "message": f"Magic Packet Wake-on-LAN enviado para {res['mac']}!",
                        "wake": res,
                    },
                )
                return

            if path == "/api/monitor/wol/devices":
                pin = str(body.get("pin", "") or self.headers.get("X-Wol-Pin", "")).strip()
                if not verify_wol_pin(pin):
                    self._send_json(401, {"ok": False, "locked": True, "error": "Senha incorreta!"})
                    return
                cfg = load_wol_config()
                action = str(body.get("action", "save")).strip()
                devices = list(cfg.get("devices", []))
                if action == "delete":
                    del_id = str(body.get("id", "")).strip()
                    devices = [d for d in devices if d.get("id") != del_id]
                else:
                    dev = body.get("device") or {}
                    norm_mac = normalize_mac(dev.get("mac", ""))
                    dev_id = str(dev.get("id") or f"pc_{int(time.time())}").strip()
                    new_item = {
                        "id": dev_id,
                        "name": str(dev.get("name") or "Meu PC").strip(),
                        "mac": norm_mac,
                        "ip": str(dev.get("ip") or "").strip(),
                        "broadcast": str(dev.get("broadcast") or "192.168.1.255").strip(),
                        "port": int(dev.get("port") or 9),
                        "icon": str(dev.get("icon") or "🖥️").strip(),
                        "notes": str(dev.get("notes") or "").strip(),
                    }
                    replaced = False
                    for idx, existing in enumerate(devices):
                        if existing.get("id") == dev_id:
                            devices[idx] = new_item
                            replaced = True
                            break
                    if not replaced:
                        devices.append(new_item)
                cfg["devices"] = devices
                save_wol_config(cfg)
                self._send_json(200, {"ok": True, "devices": devices})
                return

            if path == "/api/monitor/wol/pin":
                pin = str(body.get("pin", "") or self.headers.get("X-Wol-Pin", "")).strip()
                new_pin = str(body.get("newPin", "")).strip()
                if not verify_wol_pin(pin):
                    self._send_json(401, {"ok": False, "locked": True, "error": "Senha atual incorreta!"})
                    return
                if len(new_pin) < 4:
                    self._send_json(400, {"ok": False, "error": "A nova senha deve ter pelo menos 4 caracteres."})
                    return
                cfg = load_wol_config()
                cfg["pinHash"] = _hash_wol_pin(new_pin)
                save_wol_config(cfg)
                self._send_json(200, {"ok": True, "message": "Senha atualizada com sucesso!"})
                return

            self._send_json(404, {"ok": False, "error": "Rota não encontrada"})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})


class DualStackServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


if __name__ == "__main__":
    # Aquece delta inicial de CPU/Rede antes da primeira requisição
    collector.collect_fast()
    print(f"[TV Box Monitor] Rodando em http://0.0.0.0:{PORT}")
    server = DualStackServer(("::", PORT), MonitorHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
