"""Windows Classic Bluetooth. Resolve the advertised serial service using SDP."""
from __future__ import annotations

import ctypes
import select
import socket
import struct
import sys
import time
import uuid
from ctypes import wintypes

SPP = uuid.UUID("00001101-0000-1000-8000-00805f9b34fb")


class Search(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("authenticated", wintypes.BOOL),
                ("remembered", wintypes.BOOL), ("unknown", wintypes.BOOL),
                ("connected", wintypes.BOOL), ("inquiry", wintypes.BOOL),
                ("multiplier", ctypes.c_ubyte), ("radio", wintypes.HANDLE)]


class Device(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("address", ctypes.c_ulonglong),
                ("device_class", wintypes.DWORD), ("connected", wintypes.BOOL),
                ("remembered", wintypes.BOOL), ("authenticated", wintypes.BOOL),
                ("seen", wintypes.WORD * 8), ("used", wintypes.WORD * 8),
                ("name", wintypes.WCHAR * 248)]


def paired_devices():
    """Only Windows' remembered devices. Never pair or open a port during discovery."""
    if sys.platform != "win32":
        raise OSError("Il trasporto Veepeak richiede Windows e Bluetooth Classic.")
    api = ctypes.WinDLL("BluetoothAPIs.dll", use_last_error=True)
    first, following, close = api.BluetoothFindFirstDevice, api.BluetoothFindNextDevice, api.BluetoothFindDeviceClose
    first.argtypes = [ctypes.POINTER(Search), ctypes.POINTER(Device)]
    first.restype = wintypes.HANDLE
    following.argtypes = [wintypes.HANDLE, ctypes.POINTER(Device)]
    following.restype = wintypes.BOOL
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    search = Search(ctypes.sizeof(Search), True, True, False, True, False, 0, None)
    device = Device()
    device.size = ctypes.sizeof(Device)
    handle = first(ctypes.byref(search), ctypes.byref(device))
    if not handle:
        code = ctypes.get_last_error()
        if code in {259, 1168}:  # ERROR_NO_MORE_ITEMS, ERROR_NOT_FOUND
            return []
        if code == 6:
            raise OSError("Windows non rende disponibile una radio Bluetooth Classic (errore 6). Attivare Bluetooth nelle impostazioni e associare VEEPEAK.")
        raise OSError(f"Ricerca Bluetooth Windows non riuscita (errore {code}). Verificare che il Bluetooth sia attivo.")
    found = {}
    try:
        while True:
            name = device.name.strip()
            if name.casefold() == "veepeak" and (device.remembered or device.authenticated):
                address = int(device.address)
                found[address] = {"id": f"{address:012X}", "name": name}
            device.size = ctypes.sizeof(Device)
            if not following(handle, ctypes.byref(device)):
                code = ctypes.get_last_error()
                if code != 259:
                    raise OSError(f"Enumerazione Bluetooth incompleta (errore Windows {code}).")
                break
    finally:
        close(handle)
    return list(found.values())


def service_address(address):
    return struct.pack("<HQ16sI", 32, int(address, 16), SPP.bytes_le, 0)


def open_rfcomm(device, cancel):
    """Use Winsock service-class addressing, with no COM number or channel guess."""
    ws = ctypes.WinDLL("ws2_32.dll")
    connect = ws.connect
    connect.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int]
    connect.restype = ctypes.c_int
    ws.WSAGetLastError.restype = ctypes.c_int
    addr = service_address(device["id"])
    sock = socket.socket(32, socket.SOCK_STREAM, 3)  # AF_BTH, BTHPROTO_RFCOMM
    try:
        if cancel.is_set():
            raise InterruptedError("Connessione interrotta.")
        sock.setblocking(False)
        if connect(sock.fileno(), addr, len(addr)) != 0:
            error = ws.WSAGetLastError()
            if error not in {10035, 10036, 10037}:
                raise OSError(f"Servizio seriale Bluetooth Veepeak non raggiungibile (Winsock {error}).")
            deadline = time.monotonic() + 10
            while True:
                if cancel.is_set():
                    raise InterruptedError("Connessione interrotta.")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Il servizio Bluetooth del Veepeak non ha risposto entro 10 secondi.")
                _, writable, failed = select.select([], [sock], [sock], 0.1)
                if writable or failed:
                    error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if error or failed:
                        raise OSError(f"Collegamento Bluetooth non riuscito (Winsock {error}). Chiudere altre app OBD.")
                    break
        sock.settimeout(0.25)
        return sock
    except BaseException:
        sock.close()
        raise
