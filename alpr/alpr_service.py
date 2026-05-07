"""
ALPR: OCR + czat. Tryb domyślny — powiązany z sesją GTA (bez konsoli przez pythonw).

1) Uruchom Start_ALPR.bat (np. z autostartu Windows albo Stream Deck — jedna akcja „Otwórz plik”).
2) Skrypt czeka w tle, aż wystartuje GTA (GTA5.exe / lista w config.ini).
3) Stream Deck: akcja „Hotkey” = ten sam skrót co hotkey w config.ini (np. F13).
4) Po zamknięciu gry proces się kończy — przed kolejną sesją znów uruchom .bat (albo autostart przy każdym logowaniu).

Debug: python alpr_service.py
"""
from __future__ import annotations

import argparse
import configparser
import socket
import sys
import threading
import time
from pathlib import Path

import keyboard
import psutil
import pyperclip

from alpr_ocr import read_alpr, warm_up

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.ini"
LOCK_PORT = 58971

_lock = threading.Lock()
_log_path = ROOT / "alpr_service.log"


def _log(msg: str, *, to_console: bool) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        with open(_log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if to_console:
        print(line)


def load_config() -> configparser.ConfigParser:
    p = configparser.ConfigParser()
    if not CONFIG_PATH.is_file():
        raise FileNotFoundError(f"Brak {CONFIG_PATH} — skopiuj domyślny config.ini do folderu skryptu.")
    if not p.read(str(CONFIG_PATH), encoding="utf-8"):
        raise FileNotFoundError(f"Nie można odczytać {CONFIG_PATH}.")
    return p


def gta_running(process_names: list[str]) -> bool:
    targets = {n.strip().lower() for n in process_names if n.strip()}
    if not targets:
        return True
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name")
            if name and name.lower() in targets:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def acquire_single_instance() -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return s
    except OSError:
        s.close()
        return None


def format_chat_message(template: str, model: str, tablice: str, lokalizacja: str) -> str:
    return template.format(model=model, tablice=tablice, lokalizacja=lokalizacja)


def on_hotkey(cfg: configparser.ConfigParser, console: bool) -> None:
    if not _lock.acquire(blocking=False):
        return

    def work() -> None:
        try:
            gen = cfg["general"]
            tim = cfg["timing"]
            beh = cfg["behavior"]

            procs = [x.strip() for x in gen.get("gta_processes", "GTA5.exe").split(",")]
            if gen.getboolean("require_gta_process", fallback=True) and not gta_running(procs):
                return

            model, tablice, lokalizacja = read_alpr()
            template = gen.get("chat_template", "").strip()
            if not template:
                _log("chat_template jest pusty w config.ini", to_console=console)
                return
            try:
                msg = format_chat_message(template, model, tablice, lokalizacja)
            except KeyError as e:
                _log(f"Zły placeholder w chat_template (tylko model, tablice, lokalizacja): {e}", to_console=console)
                return

            delay = tim.getfloat("delay_after_chat_open", fallback=0.45)
            write_delay = tim.getfloat("write_delay_sec", fallback=0.006)
            open_chat = beh.getboolean("open_chat_with_t", fallback=True)
            chat_key = beh.get("chat_open_key", "t").strip() or "t"
            strip_lead = beh.getboolean("strip_leading_chat_key", fallback=False)
            use_clip = beh.getboolean("use_clipboard_paste", fallback=False)

            if open_chat:
                keyboard.send(chat_key)
                time.sleep(delay)
                if strip_lead:
                    keyboard.send("backspace")
                    time.sleep(0.05)
            else:
                time.sleep(delay)

            if use_clip:
                try:
                    old = pyperclip.paste()
                except Exception:
                    old = ""
                try:
                    pyperclip.copy(msg)
                    time.sleep(0.03)
                    keyboard.send("ctrl+v")
                finally:
                    time.sleep(0.03)
                    try:
                        pyperclip.copy(old)
                    except Exception:
                        pass
            else:
                keyboard.write(msg, delay=write_delay)
        except Exception as e:
            _log(f"Błąd macro: {e}", to_console=console)
        finally:
            _lock.release()

    threading.Thread(target=work, daemon=True).start()


def wait_until_gta(cfg: configparser.ConfigParser, console: bool) -> None:
    wait = cfg.getboolean("general", "wait_for_gta_on_startup", fallback=True)
    bound = cfg.getboolean("general", "exit_when_gta_closes", fallback=True)
    if not wait and not bound:
        return
    procs = [x.strip() for x in cfg["general"].get("gta_processes", "GTA5.exe").split(",")]
    _log("Oczekiwanie na proces gry…", to_console=console)
    while not gta_running(procs):
        time.sleep(1.2)
    _log("Wykryto grę — skrót Stream Deck / hotkey aktywny.", to_console=console)


def run_session(cfg: configparser.ConfigParser, console: bool, inst: socket.socket) -> None:
    """Od wykrycia GTA do zamknięcia gry (lub tryb bez końca)."""
    procs = [x.strip() for x in cfg["general"].get("gta_processes", "GTA5.exe").split(",")]
    exit_with_gta = cfg.getboolean("general", "exit_when_gta_closes", fallback=True)

    wait_until_gta(cfg, console)

    if console:
        print("Ładowanie OCR…")
    warm_up()

    hk = cfg["general"].get("hotkey", "f13").strip()
    if console:
        print(f"ALPR: skrót [{hk}] — Stream Deck: ta sama kombinacja.")
        print("Ctrl+C = koniec (tylko tryb konsoli).")

    try:
        keyboard.add_hotkey(hk, lambda: on_hotkey(cfg, console))
    except OSError as e:
        msg = f"Nie udało się zarejestrować skrótu {hk!r}: {e}. Uruchom jako administrator."
        if console:
            print(msg)
        else:
            _log(msg, to_console=False)
        sys.exit(1)

    if exit_with_gta:
        try:
            poll = 0.6
            while gta_running(procs):
                time.sleep(poll)
        finally:
            try:
                keyboard.unhook_all()
            except Exception:
                pass
            _log("GTA zakończone — wyjście z serwisu ALPR.", to_console=console)
            try:
                inst.close()
            except OSError:
                pass
            sys.exit(0)

    try:
        keyboard.wait()
    except KeyboardInterrupt:
        if console:
            print("Zakończono.")
    finally:
        try:
            keyboard.unhook_all()
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--background", "-b", action="store_true", help="Bez konsoli (pythonw); logi w alpr_service.log")
    args = ap.parse_args()
    console = not args.background

    inst = acquire_single_instance()
    if inst is None:
        if console:
            print("ALPR już działa (jedna instancja).")
        sys.exit(0)

    try:
        cfg = load_config()
    except FileNotFoundError as e:
        if console:
            print(e)
        else:
            _log(str(e), to_console=False)
        try:
            inst.close()
        except OSError:
            pass
        sys.exit(1)

    try:
        run_session(cfg, console, inst)
    except KeyboardInterrupt:
        if console:
            print("Zakończono.")
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        try:
            inst.close()
        except OSError:
            pass


if __name__ == "__main__":
    main()
