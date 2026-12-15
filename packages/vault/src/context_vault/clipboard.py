"""Concealed macOS Pasteboard delivery with anti-collection markers and TTL auto-clear.

Writes decrypted secrets directly to macOS `NSPasteboard` tagged with:
  - `org.nspasteboard.ConcealedType`
  - `org.nspasteboard.TransientType`

Clip for Agent (`ClipContextCollector`) drops any clipboard item carrying these UTIs so
copied Vault secrets never flow back into Raw Memory L0/L1 storage.

A detached background timer (or foreground `--wait`) clears the pasteboard upon TTL
expiry ONLY if `changeCount` has not advanced (i.e. the user or another app did not
overwrite the clipboard in the meantime). Plaintext secrets are NEVER passed via CLI
arguments, environment variables, temp files, or stdout.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

CONCEALED_TYPE = "org.nspasteboard.ConcealedType"
TRANSIENT_TYPE = "org.nspasteboard.TransientType"
VAULT_BLIND_COPY_TYPE = "app.rawmemory.vault.blind-copy"
PLAIN_TEXT_TYPE = "public.utf8-plain-text"
PNG_IMAGE_TYPE = "public.png"
JPEG_IMAGE_TYPE = "public.jpeg"
CONCEALED_UTIS: tuple[str, str] = (CONCEALED_TYPE, TRANSIENT_TYPE)

_NS_UTF8_STRING_ENCODING = 4


class ClipboardBackend(Protocol):
    """Minimal pasteboard interface enabling deterministic isolated unit tests."""

    def write_concealed(self, value: str) -> int: ...

    def write_concealed_image(self, data: bytes, mime_type: str) -> int: ...

    def change_count(self) -> int: ...

    def clear_if_unchanged(self, expected_change_count: int) -> bool: ...


class MemoryClipboardBackend:
    """In-memory pasteboard double for safe, isolated unit tests (zero host side effects)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._change_count = 0
        self.text: str | None = None
        self.image_bytes: bytes | None = None
        self.image_mime: str | None = None
        self.types: list[str] = []
        self.clear_attempts: list[tuple[int, bool]] = []

    def write_concealed(self, value: str) -> int:
        with self._lock:
            self._change_count += 1
            self.text = value
            self.image_bytes = None
            self.image_mime = None
            self.types = [PLAIN_TEXT_TYPE, CONCEALED_TYPE, TRANSIENT_TYPE, VAULT_BLIND_COPY_TYPE]
            return self._change_count

    def write_concealed_image(self, data: bytes, mime_type: str) -> int:
        mime = (mime_type or "").split(";", 1)[0].strip().lower()
        if mime not in {"image/png", "image/jpeg"}:
            raise ValueError(f"Concealed clipboard image requires image/png or image/jpeg, got {mime_type!r}")
        uti = PNG_IMAGE_TYPE if mime == "image/png" else JPEG_IMAGE_TYPE
        with self._lock:
            self._change_count += 1
            self.text = None
            self.image_bytes = bytes(data)
            self.image_mime = mime
            self.types = [uti, CONCEALED_TYPE, TRANSIENT_TYPE]
            return self._change_count

    def write_plain(self, value: str) -> int:
        with self._lock:
            self._change_count += 1
            self.text = value
            self.image_bytes = None
            self.image_mime = None
            self.types = [PLAIN_TEXT_TYPE]
            return self._change_count

    def change_count(self) -> int:
        with self._lock:
            return self._change_count

    def clear_if_unchanged(self, expected_change_count: int) -> bool:
        with self._lock:
            matched = self._change_count == expected_change_count
            self.clear_attempts.append((expected_change_count, matched))
            if not matched:
                return False
            self.text = None
            self.image_bytes = None
            self.image_mime = None
            self.types = []
            self._change_count += 1
            return True


class _MacOSObjCBridge:
    """Lazy ctypes bindings for macOS AppKit NSPasteboard (arm64/x86_64 safe)."""

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise RuntimeError("Concealed macOS pasteboard is only supported on macOS (darwin)")
        self.objc = ctypes.CDLL("/usr/lib/libobjc.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")

        self.objc.objc_getClass.restype = ctypes.c_void_p
        self.objc.objc_getClass.argtypes = [ctypes.c_char_p]
        self.objc.sel_registerName.restype = ctypes.c_void_p
        self.objc.sel_registerName.argtypes = [ctypes.c_char_p]

        self.msg_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", self.objc)
        )
        self.msg_id_id = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", self.objc))
        self.msg_id_bytes = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
        )(("objc_msgSend", self.objc))
        self.msg_id_bytes_len = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
        )(("objc_msgSend", self.objc))
        self.msg_bool_id = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", self.objc))
        self.msg_bool_id_id = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", self.objc))
        self.msg_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", self.objc)
        )
        self.msg_ulong = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", self.objc)
        )
        self.msg_id_ulong = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", self.objc))
        self.msg_cstr = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", self.objc)
        )
        self.msg_void = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", self.objc)
        )

    def cls(self, name: bytes) -> int:
        ptr = self.objc.objc_getClass(name)
        if not ptr:
            raise RuntimeError(f"Objective-C class not available: {name.decode('ascii', 'replace')}")
        return int(ptr)

    def sel(self, name: bytes) -> int:
        return int(self.objc.sel_registerName(name))

    def nsstr(self, value: str) -> int:
        raw = value.encode("utf-8")
        obj = self.msg_id(self.cls(b"NSString"), self.sel(b"alloc"))
        inited = self.msg_id_bytes(
            obj,
            self.sel(b"initWithBytes:length:encoding:"),
            raw,
            len(raw),
            _NS_UTF8_STRING_ENCODING,
        )
        return int(self.msg_id(inited, self.sel(b"autorelease")))


_BRIDGE_LOCK = threading.Lock()
_BRIDGE_SINGLETON: _MacOSObjCBridge | None = None


def _get_bridge() -> _MacOSObjCBridge:
    global _BRIDGE_SINGLETON
    with _BRIDGE_LOCK:
        if _BRIDGE_SINGLETON is None:
            _BRIDGE_SINGLETON = _MacOSObjCBridge()
        return _BRIDGE_SINGLETON


class MacOSConcealedClipboard:
    """Direct macOS `NSPasteboard` writer tagging ConcealedType & TransientType."""

    def __init__(self, *, pasteboard_name: str | None = None) -> None:
        self.pasteboard_name = pasteboard_name

    def _pasteboard(self, b: _MacOSObjCBridge) -> int:
        pb_cls = b.cls(b"NSPasteboard")
        if self.pasteboard_name:
            pb = b.msg_id_id(pb_cls, b.sel(b"pasteboardWithName:"), b.nsstr(self.pasteboard_name))
        else:
            pb = b.msg_id(pb_cls, b.sel(b"generalPasteboard"))
        if not pb:
            raise RuntimeError("Failed to obtain macOS NSPasteboard instance")
        return int(pb)

    def write_concealed(self, value: str) -> int:
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            b.msg_long(pb, b.sel(b"clearContents"))

            item = b.msg_id(b.msg_id(b.cls(b"NSPasteboardItem"), b.sel(b"alloc")), b.sel(b"init"))
            item = b.msg_id(item, b.sel(b"autorelease"))
            ok_str = b.msg_bool_id_id(
                item,
                b.sel(b"setString:forType:"),
                b.nsstr(value),
                b.nsstr(PLAIN_TEXT_TYPE),
            )
            empty_data = b.msg_id(b.cls(b"NSData"), b.sel(b"data"))
            ok_conc = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                empty_data,
                b.nsstr(CONCEALED_TYPE),
            )
            ok_tran = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                empty_data,
                b.nsstr(TRANSIENT_TYPE),
            )
            ok_vbc = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                empty_data,
                b.nsstr(VAULT_BLIND_COPY_TYPE),
            )
            arr = b.msg_id_id(b.cls(b"NSArray"), b.sel(b"arrayWithObject:"), item)
            ok_write = b.msg_bool_id(pb, b.sel(b"writeObjects:"), arr)
            if not (ok_str and ok_conc and ok_tran and ok_vbc and ok_write):
                raise RuntimeError("Failed to write concealed item to macOS NSPasteboard")
            return int(b.msg_long(pb, b.sel(b"changeCount")))
        finally:
            b.msg_void(pool, b.sel(b"drain"))

    def write_concealed_image(self, data: bytes, mime_type: str) -> int:
        mime = (mime_type or "").split(";", 1)[0].strip().lower()
        if mime not in {"image/png", "image/jpeg"}:
            raise ValueError(f"Concealed clipboard image requires image/png or image/jpeg, got {mime_type!r}")
        uti = PNG_IMAGE_TYPE if mime == "image/png" else JPEG_IMAGE_TYPE
        raw = bytes(data)
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            b.msg_long(pb, b.sel(b"clearContents"))

            item = b.msg_id(b.msg_id(b.cls(b"NSPasteboardItem"), b.sel(b"alloc")), b.sel(b"init"))
            item = b.msg_id(item, b.sel(b"autorelease"))
            img_data = b.msg_id_bytes_len(
                b.cls(b"NSData"),
                b.sel(b"dataWithBytes:length:"),
                raw,
                len(raw),
            )
            ok_img = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                img_data,
                b.nsstr(uti),
            )
            empty_data = b.msg_id(b.cls(b"NSData"), b.sel(b"data"))
            ok_conc = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                empty_data,
                b.nsstr(CONCEALED_TYPE),
            )
            ok_tran = b.msg_bool_id_id(
                item,
                b.sel(b"setData:forType:"),
                empty_data,
                b.nsstr(TRANSIENT_TYPE),
            )
            arr = b.msg_id_id(b.cls(b"NSArray"), b.sel(b"arrayWithObject:"), item)
            ok_write = b.msg_bool_id(pb, b.sel(b"writeObjects:"), arr)
            if not (ok_img and ok_conc and ok_tran and ok_write):
                raise RuntimeError("Failed to write concealed image to macOS NSPasteboard")
            return int(b.msg_long(pb, b.sel(b"changeCount")))
        finally:
            b.msg_void(pool, b.sel(b"drain"))

    def change_count(self) -> int:
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            return int(b.msg_long(pb, b.sel(b"changeCount")))
        finally:
            b.msg_void(pool, b.sel(b"drain"))

    def clear_if_unchanged(self, expected_change_count: int) -> bool:
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            current = int(b.msg_long(pb, b.sel(b"changeCount")))
            if current != expected_change_count:
                return False
            b.msg_long(pb, b.sel(b"clearContents"))
            return True
        finally:
            b.msg_void(pool, b.sel(b"drain"))

    def read_types(self) -> list[str]:
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            types_arr = b.msg_id(pb, b.sel(b"types"))
            if not types_arr:
                return []
            count = int(b.msg_ulong(types_arr, b.sel(b"count")))
            out: list[str] = []
            for idx in range(count):
                ns_t = b.msg_id_ulong(types_arr, b.sel(b"objectAtIndex:"), idx)
                cstr = b.msg_cstr(ns_t, b.sel(b"UTF8String"))
                if cstr:
                    out.append(cstr.decode("utf-8", errors="replace"))
            return out
        finally:
            b.msg_void(pool, b.sel(b"drain"))

    def read_text(self) -> str | None:
        b = _get_bridge()
        pool = b.msg_id(b.msg_id(b.cls(b"NSAutoreleasePool"), b.sel(b"alloc")), b.sel(b"init"))
        try:
            pb = self._pasteboard(b)
            ns_s = b.msg_id_id(pb, b.sel(b"stringForType:"), b.nsstr(PLAIN_TEXT_TYPE))
            if not ns_s:
                return None
            cstr = b.msg_cstr(ns_s, b.sel(b"UTF8String"))
            return cstr.decode("utf-8", errors="replace") if cstr is not None else None
        finally:
            b.msg_void(pool, b.sel(b"drain"))


def default_clipboard_backend() -> ClipboardBackend:
    if sys.platform != "darwin":
        raise RuntimeError("Concealed Vault clipboard delivery currently requires macOS")
    return MacOSConcealedClipboard()


def schedule_clipboard_clear(
    ttl_seconds: float,
    expected_change_count: int,
    *,
    wait: bool = False,
    backend: ClipboardBackend | None = None,
    on_tick: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Schedule automatic clipboard erasure after `ttl_seconds` iff `changeCount` matches."""
    ttl = float(ttl_seconds)
    if ttl <= 0 or ttl > 3600:
        raise ValueError("Clipboard TTL must be between 0.01 and 3600 seconds")

    cb = backend or default_clipboard_backend()
    if wait:
        if on_tick and ttl >= 1.0:
            remaining = int(round(ttl))
            while remaining > 0:
                on_tick(remaining)
                time.sleep(1.0)
                remaining -= 1
            on_tick(0)
        else:
            time.sleep(ttl)
        cleared = cb.clear_if_unchanged(expected_change_count)
        return {"auto_clear_mode": "foreground_wait", "cleared": cleared}

    if isinstance(cb, MacOSConcealedClipboard):
        cmd = [
            sys.executable,
            "-m",
            "context_vault.clipboard",
            "--clear-after",
            f"{ttl}",
            "--change-count",
            str(expected_change_count),
        ]
        if cb.pasteboard_name:
            cmd.extend(["--pasteboard-name", cb.pasteboard_name])
        env = dict(os.environ)
        vault_src = str(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        existing_pp = env.get("PYTHONPATH", "")
        if vault_src not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{vault_src}{os.pathsep}{existing_pp}" if existing_pp else vault_src
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return {"auto_clear_mode": "detached_timer", "timer_pid": proc.pid}

    timer = threading.Timer(ttl, cb.clear_if_unchanged, args=(expected_change_count,))
    timer.daemon = True
    timer.start()
    return {"auto_clear_mode": "thread_timer", "timer": timer}


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Internal Vault concealed-clipboard TTL clearer")
    parser.add_argument("--clear-after", type=float, required=True)
    parser.add_argument("--change-count", type=int, required=True)
    parser.add_argument("--pasteboard-name", type=str, default=None)
    args = parser.parse_args(argv)
    ttl = max(0.01, min(float(args.clear_after), 3600.0))
    time.sleep(ttl)
    cb = MacOSConcealedClipboard(pasteboard_name=args.pasteboard_name)
    cb.clear_if_unchanged(args.change_count)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
