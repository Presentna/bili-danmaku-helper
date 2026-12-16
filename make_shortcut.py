# -*- coding: utf-8 -*-
"""用 IShellLink 生成 Windows 快捷方式（ctypes 直调 COM，不依赖 pywin32）"""
import ctypes
import os
import sys
from ctypes import POINTER, byref, c_int, c_void_p, c_wchar_p

ole32 = ctypes.oledll.ole32
ole32.CoInitialize(None)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(s):
    g = GUID()
    ole32.CLSIDFromString(c_wchar_p(s), byref(g))
    return g


CLSID_ShellLink = _guid("{00021401-0000-0000-C000-000000000046}")
IID_IShellLinkW = _guid("{000214F9-0000-0000-C000-000000000046}")
IID_IPersistFile = _guid("{0000010B-0000-0000-C000-000000000046}")


def _call(obj, idx, argtypes, args, restype=ctypes.c_long):
    vt = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vt[idx])
    return fn(obj, *args)


def make_shortcut(lnk_path, target, workdir, icon, desc=""):
    psl = c_void_p()
    ole32.CoCreateInstance(byref(CLSID_ShellLink), None, 1,
                           byref(IID_IShellLinkW), byref(psl))
    if not psl:
        raise RuntimeError("CoCreateInstance 失败")

    _call(psl, 20, [c_wchar_p], [os.path.abspath(target)])          # SetPath
    _call(psl, 9, [c_wchar_p], [os.path.abspath(workdir)])          # SetWorkingDirectory
    if desc:
        _call(psl, 7, [c_wchar_p], [desc])                          # SetDescription
    if icon and os.path.exists(icon):
        _call(psl, 17, [c_wchar_p, c_int], [os.path.abspath(icon), 0])  # SetIconLocation
    _call(psl, 15, [c_int], [1])                                    # SetShowCmd

    ppf = c_void_p()
    _call(psl, 0, [POINTER(GUID), POINTER(c_void_p)],
          [byref(IID_IPersistFile), byref(ppf)])                    # QueryInterface
    if not ppf:
        raise RuntimeError("拿不到 IPersistFile")
    hr = _call(ppf, 6, [c_wchar_p, c_int], [os.path.abspath(lnk_path), 1])  # Save
    _call(ppf, 2, [], [])
    _call(psl, 2, [], [])
    return hr


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    tgt = sys.argv[2] if len(sys.argv) > 2 else os.path.join(d, "启动.bat")
    out = sys.argv[3] if len(sys.argv) > 3 else os.path.join(d, "B站小工具箱.lnk")
    hr = make_shortcut(out, tgt, d, os.path.join(d, "web", "app.ico"),
                       "B站小工具箱 - 弹幕 + 表情包")
    print("HRESULT", hr, "| 生成", out, os.path.getsize(out), "字节")
