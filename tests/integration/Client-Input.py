"""Local Windows input driver. Never activates a window or injects into a process.
Opt-in F8 in Minecraft, foreground PID checked on every press and while held.
"""
import ctypes as C
from ctypes import wintypes as W
import time
import psutil

class FocusLost(RuntimeError): pass
class Cancelled(FocusLost): pass

class Driver:
    def __init__(self, path):
        self.path=path
        self.u=C.WinDLL('user32',use_last_error=True)
        self.u.GetForegroundWindow.restype=W.HWND
        self.u.GetWindowThreadProcessId.argtypes=[W.HWND,C.POINTER(W.DWORD)]
        self.u.GetAsyncKeyState.argtypes=[C.c_int]
        self.u.GetAsyncKeyState.restype=C.c_short
        self.u.MapVirtualKeyW.argtypes=[W.UINT,W.UINT]
        self.u.MapVirtualKeyW.restype=W.UINT
        ULONG_PTR=C.c_size_t
        class Mouse(C.Structure):
            _fields_=[('dx',W.LONG),('dy',W.LONG),('data',W.DWORD),('flags',W.DWORD),('time',W.DWORD),('extra',ULONG_PTR)]
        class Keyboard(C.Structure):
            _fields_=[('vk',W.WORD),('scan',W.WORD),('flags',W.DWORD),('time',W.DWORD),('extra',ULONG_PTR)]
        class Hardware(C.Structure):
            _fields_=[('msg',W.DWORD),('lo',W.WORD),('hi',W.WORD)]
        class Payload(C.Union):
            _fields_=[('mouse',Mouse),('key',Keyboard),('hardware',Hardware)]
        class Input(C.Structure):
            _fields_=[('kind',W.DWORD),('data',Payload)]
        self.Input,self.Mouse,self.Keyboard=Input,Mouse,Keyboard
        self.u.SendInput.argtypes=[W.UINT,C.POINTER(Input),C.c_int]
        self.u.SendInput.restype=W.UINT
        self.target=None

    def foreground(self):
        hwnd=self.u.GetForegroundWindow(); pid=W.DWORD()
        if not hwnd: return None
        self.u.GetWindowThreadProcessId(hwnd,C.byref(pid))
        try:
            p=psutil.Process(pid.value)
            if p.name().lower() not in ('minecraft.windows.exe','minecraft.exe','minecraftwin.exe'): return None
            return (int(hwnd),pid.value,p.create_time())
        except (psutil.Error,ValueError): return None

    def check(self):
        foreground=self.foreground()
        if foreground and self.u.GetAsyncKeyState(0x1B)&0x8000:
            raise Cancelled('Escape pressed; client automation cancelled.')
        if self.target is None or foreground!=self.target:
            raise FocusLost('Minecraft lost foreground focus. No further input sent.')

    def arm(self, alive, timeout=180):
        # Require a fresh F8 press while game has focus; never capture a held key from elsewhere.
        deadline=time.monotonic()+timeout; was_down=True
        while time.monotonic()<deadline:
            if not alive(): raise FocusLost('Test server stopped before client automation.')
            down=bool(self.u.GetAsyncKeyState(0x77)&0x8000)
            target=self.foreground()
            if target and self.u.GetAsyncKeyState(0x1B)&0x8000:
                raise Cancelled('Escape pressed; client automation cancelled.')
            if target and (self.target is None or target==self.target) and down and not was_down:
                self.target=target
                self.note('armed')
                while self.u.GetAsyncKeyState(0x77)&0x8000:
                    self.check();time.sleep(.03)
                self.wait(.5); return
            was_down=down;time.sleep(.03)
        raise FocusLost('F8 not received in the Minecraft window; no client input was sent.')

    def note(self,msg):
        with self.path.open('a',encoding='utf-8') as f:f.write(f'{time.monotonic():.3f} {msg}\n')

    def wait(self,seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            self.check();time.sleep(min(.05,max(0,end-time.monotonic())))
        self.check()

    def _send(self,kind,value,up=False):
        i=self.Input(); i.kind=kind
        if kind==1:
            scan=self.u.MapVirtualKeyW(value,0)
            if not scan: raise RuntimeError('No scan code for input')
            i.data.key=self.Keyboard(0,scan,0x0008|(0x0002 if up else 0),0,0)
        else:
            flags=(0x0004 if up else 0x0002) if value=='left' else (0x0010 if up else 0x0008)
            i.data.mouse=self.Mouse(0,0,0,flags,0,0)
        if self.u.SendInput(1,C.byref(i),C.sizeof(i))!=1:
            raise OSError(C.get_last_error(),'SendInput failed; run Minecraft and the test runner at the same privilege level.')

    def hold(self,kind,value,seconds):
        self.check();self.note(f'down {value} duration={seconds}')
        self._send(kind,value)
        try:self.wait(seconds)
        finally:
            # Always release a key/button we pressed, even if focus changed. Never send new down events.
            self._send(kind,value,True);self.note(f'up {value}')

    def key(self,vk,seconds=.1): self.hold(1,vk,seconds)
    def mouse(self,button,seconds=.1): self.hold(0,button,seconds)
