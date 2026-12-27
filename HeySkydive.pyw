"""Hey Skydive for Windows 11. Python 3.13, PyAudio, NumPy, pywin32.
On wake, start Skydive if its taskbar window is absent. The first launch opens setup. No audio files or screen recordings are written.
Ctrl+Alt+Shift+K opens settings. Ctrl+Alt+Shift+T tests Ctrl+Shift+Space.
"""
import ctypes as ct
import os, sys, time, threading, queue, shutil, collections
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

try:
    import numpy as np
    import pyaudio, win32api as api, win32gui as gui, win32con as C
    import win32event, win32com.client, winsound
except ImportError as exc:
    messagebox.showerror("Hey Skydive", f"{exc}\nUse the Python 3.13 installation with PyAudio, NumPy and pywin32.")
    raise SystemExit(1)

BASE=Path(os.environ["LOCALAPPDATA"])/"HeySkydive"
PROFILE=BASE/"settings.npz"
PAUSE=BASE/"paused"
CLASS="HeySkydiveLocalApp"
EVENTS=queue.SimpleQueue()
RATE=16000
STEP=320

def save_profile(path, name, samples):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    with tmp.open("wb") as f:
        np.savez_compressed(f,device=name,a=samples[0],b=samples[1],c=samples[2])
    tmp.replace(path)

def load_profile(path):
    with np.load(path,allow_pickle=False) as f:
        patterns=[f[k] for k in "abc"]
        if any(x.ndim!=2 or x.shape[1]!=14 for x in patterns):
            raise ValueError("Invalid calibration")
        return str(f["device"]),patterns

def devices():
    audio=pyaudio.PyAudio()
    try:
        return {d["name"]:i for i in range(audio.get_device_count())
                if (d:=audio.get_device_info_by_index(i))["hostApi"]==0
                and d["maxInputChannels"] and i!=0}
    finally:
        audio.terminate()

# Use the same streaming boundaries and feature extraction for training and detection.
hz=np.fft.rfftfreq(512,1/RATE)
edges=700*np.expm1(np.linspace(np.log1p(100/700),np.log1p(7200/700),30))
filters=np.array([np.clip(np.minimum((hz-a)/(b-a),(c-hz)/(c-b)),0,1)
                  for a,b,c in zip(edges,edges[1:],edges[2:])])
dct=np.cos(np.pi/28*(np.arange(28)[:,None]+.5)*np.arange(1,15))
window=np.hanning(400)

def signature(pcm):
    x=np.frombuffer(pcm,dtype="<i2").astype(float)
    if x.size<5600: return None
    slices=np.lib.stride_tricks.sliding_window_view(x,400)[::160]
    strength=np.sqrt((slices*slices).mean(axis=1))
    floor=np.percentile(strength,10)
    use=np.flatnonzero(strength>max(10,1.9*floor,.055*np.percentile(strength,96)))
    if not len(use) or not 34<=use[-1]-use[0]<=240: return None
    x[1:]=x[1:]-.97*x[:-1]
    selected=slices[use[0]:use[-1]+1]*window
    spectrum=abs(np.fft.rfft(selected,n=512))**2
    coefs=np.log1p(spectrum@filters.T)@dct
    coefs=(coefs-coefs.mean(axis=0))/np.maximum(coefs.std(axis=0),3)
    smoothed=(coefs[:-2]+coefs[1:-1]+coefs[2:])[::2]
    return (smoothed/np.maximum(np.linalg.norm(smoothed,axis=1)[:,None],.01)).astype("f")

def score(left,right):
    if left is None or right is None or not .55<len(left)/len(right)<1.82: return 1.
    costs=1-left@right.T
    n,m=costs.shape
    prev=[0.]+[np.inf]*m
    for i,row in enumerate(costs.tolist(),1):
        cur=[np.inf]*(m+1)
        for j in range(max(1,int(m*(i/n-.2))),min(m,int(m*(i/n+.2)))+1):
            c=row[j-1]
            cur[j]=min(prev[j-1]+2*c,cur[j-1]+c+.1,prev[j]+c+.1)
        prev=cur
    return float(prev[m]/(m+n))

def match(sample,patterns):
    scores=sorted(score(sample,p) for p in patterns)
    if len(scores)!=3: return False
    spread=sorted(score(patterns[i],patterns[j]) for i,j in ((0,1),(0,2),(1,2)))[1]
    limit=min(.405,max(.15,spread+.08))
    return scores[0]<limit and scores[1]<limit+.045

class Segmenter:
    def __init__(self):
        self.pre=collections.deque(maxlen=12)
        self.blocks=[]
        self.floor=8.
        self.quiet=self.rise=0
        self.skip=False

    def feed(self,data):
        pcm=np.frombuffer(data,dtype="<i2").astype(float)
        level=float(np.sqrt(np.mean(pcm**2)))
        loud=level>max(18,3*self.floor)
        self.quiet=0 if loud else self.quiet+1
        self.rise=self.rise+1 if loud else 0
        segment=None
        if self.skip:
            if self.quiet>=12: self.skip=False
        elif not self.blocks:
            self.pre.append(data)
            if not loud:
                self.floor=.94*self.floor+.06*level
            if self.rise>=3:
                self.blocks=list(self.pre)
                self.pre.clear()
        else:
            self.blocks.append(data)
            if self.quiet>=18 or len(self.blocks)>150:
                if self.quiet>=18:
                    segment=signature(b"".join(self.blocks))
                else:
                    self.skip=True
                    self.floor=max(self.floor,level*.45)
                self.blocks=[]
        return level,segment

def capture(stop,number,name):
    pa=None
    stream=None
    try:
        pa=pyaudio.PyAudio()
        idx=next((i for i in range(1,pa.get_device_count()) if
                  (d:=pa.get_device_info_by_index(i))["hostApi"]==0 and d["name"]==name),None)
        if idx is None: raise RuntimeError("Selected microphone unavailable")
        stream=pa.open(format=pyaudio.paInt16,channels=1,rate=RATE,input=True,
                       input_device_index=idx,frames_per_buffer=STEP)
        seg=Segmenter()
        EVENTS.put(("ready",number,None))
        tick=0
        while not stop.is_set():
            level,sample=seg.feed(stream.read(STEP,exception_on_overflow=False))
            tick+=1
            if tick%4==0: EVENTS.put(("level",number,level))
            if sample is not None: EVENTS.put(("speech",number,sample))
    except Exception as e:
        EVENTS.put(("error",number,str(e)))
    finally:
        if stream: stream.close()
        if pa: pa.terminate()

SKYDIVE_APP = r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!Skydive"

def taskbar_window():
    # The per-launch suffix changes. The taskbar window remains when the bar is hidden.
    found=[]
    def inspect(hwnd,unused):
        try:
            if gui.GetClassName(hwnd).startswith("OpenAI.Skydive.Taskbar."):
                found.append(hwnd)
        except gui.error:
            pass  # Window closed while enumerating.
    gui.EnumWindows(inspect,None)
    return found[0] if found else None


def held_keys():
    return ", ".join(label for key,label in ((16,"Shift"),(17,"Ctrl"),(18,"Alt"),(91,"Win"),(92,"Win"),(32,"Space"),(1,"left mouse"),(2,"right mouse"))
                     if api.GetAsyncKeyState(key) & 0x8000)


def send_voice_shortcut():
    import ctypes as ct
    from ctypes import wintypes as wt
    class Key(ct.Structure):
        _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                    ("time", wt.DWORD), ("extra", ct.c_size_t)]
    class Payload(ct.Union):
        _fields_ = [("key", Key), ("pad", ct.c_byte * (32 if ct.sizeof(ct.c_void_p)==8 else 24))]
    class Input(ct.Structure):
        _fields_ = [("kind", wt.DWORD), ("payload", Payload)]
    keys = (C.VK_CONTROL, C.VK_SHIFT, C.VK_SPACE)
    events = (Input*6)()
    for i, vk in enumerate(keys + keys[::-1]):
        events[i].kind = 1
        events[i].payload.key = Key(vk, 0, 0 if i < 3 else C.KEYEVENTF_KEYUP, 0, 0)
    if held_keys():
        return False
    sent=ct.windll.user32.SendInput(6, events, ct.sizeof(Input))
    if sent!=6:
        if 0<sent<6:
            down=min(sent,6-sent)
            release=(Input*down)(*events[6-down:])
            ct.windll.user32.SendInput(down,release,ct.sizeof(Input))
        raise OSError("Windows blocked Ctrl+Shift+Space. Check the Skydive shortcut in Settings.")
    return True

def tray():
    event=C.WM_APP+18
    restart=gui.RegisterWindowMessage("TaskbarCreated")
    icon=gui.LoadIcon(0,C.IDI_INFORMATION)
    def add(h):
        gui.Shell_NotifyIcon(gui.NIM_ADD,(h,1,gui.NIF_ICON|gui.NIF_TIP|gui.NIF_MESSAGE,event,icon,"Hey Skydive"))
    def handler(h,msg,wp,lp):
        if msg==restart:
            add(h)
        elif msg==C.WM_HOTKEY:
            EVENTS.put(({1:"show",2:"test"}[wp],0,None))
        elif msg==event and lp in (C.WM_LBUTTONUP,C.WM_RBUTTONUP):
            if lp==C.WM_LBUTTONUP:
                EVENTS.put(("show",0,None))
            else:
                menu=gui.CreatePopupMenu()
                try:
                    for i,label in enumerate(("Settings","Pause or resume","Exit"),1):
                        gui.AppendMenu(menu,0,i,label)
                    try: gui.SetForegroundWindow(h)
                    except Exception: pass
                    x,y=gui.GetCursorPos()
                    picked=gui.TrackPopupMenu(menu,C.TPM_RETURNCMD|C.TPM_RIGHTBUTTON,x,y,0,h,None)
                    if picked: EVENTS.put((["","show","pause","quit"][picked],0,None))
                finally: gui.DestroyMenu(menu)
        elif msg==C.WM_APP+21: EVENTS.put(("show",0,None))
        elif msg==C.WM_CLOSE:
            try: gui.Shell_NotifyIcon(gui.NIM_DELETE,(h,1))
            except Exception: pass
            gui.DestroyWindow(h)
        elif msg==C.WM_DESTROY: gui.PostQuitMessage(0)
        else: return gui.DefWindowProc(h,msg,wp,lp)
        return 0
    wc=gui.WNDCLASS()
    wc.hInstance=api.GetModuleHandle(None)
    wc.lpszClassName=CLASS
    wc.lpfnWndProc=handler
    h=gui.CreateWindow(gui.RegisterClass(wc),"Hey Skydive",0,0,0,0,0,0,0,wc.hInstance,None)
    try: add(h)
    except Exception: EVENTS.put(("notice",0,"Tray unavailable. Reopen the script for settings."))
    for i,key in enumerate("KT",1):
        if not ct.windll.user32.RegisterHotKey(h,i,0x4007,ord(key)):
            EVENTS.put(("notice",0,"Shortcut unavailable: Ctrl+Alt+Shift+"+key))
    gui.PumpMessages()

def install(auto):
    shell=win32com.client.Dispatch("WScript.Shell")
    BASE.mkdir(exist_ok=True,parents=True)
    local=BASE/"HeySkydive.pyw"
    source=Path(__file__).resolve()
    if local.resolve()!=source:
        tmp=BASE/"installer.tmp"
        shutil.copyfile(source,tmp)
        tmp.replace(local)
    for folder in ("Desktop","Startup"):
        path=Path(shell.SpecialFolders(folder))/"Skydive Voice.lnk"
        if folder=="Startup" and not auto:
            if path.exists():
                link=shell.CreateShortcut(str(path))
                if "skydive" in link.Arguments.lower(): path.unlink()
            continue
        if path.exists() and "skydive" not in shell.CreateShortcut(str(path)).Arguments.lower():
            raise RuntimeError("A different shortcut already uses "+str(path))
        link=shell.CreateShortcut(str(path))
        link.TargetPath=str(Path(sys.executable).with_name("pythonw.exe"))
        link.Arguments='"'+str(local)+'" '+("--background" if folder=="Startup" else "--settings")
        link.WorkingDirectory=str(BASE)
        link.IconLocation=os.path.join(os.environ["WINDIR"],"System32","mmsys.cpl")+",0"
        link.Save()
        if not path.exists(): raise OSError("Could not save "+str(path))
    for suffix in ("","4","5","6","7"):
        old=gui.FindWindow("SkydiveBackgroundVoice"+suffix,"Hey Skydive")
        if old:
            gui.PostMessage(old,C.WM_CLOSE,0,0)
            for _ in range(40):
                if not gui.IsWindow(old): break
                time.sleep(.05)
            if gui.IsWindow(old): raise RuntimeError("Please exit the previous Skydive listener and retry.")

class App:
    def __init__(self,root):
        self.root=root
        root.title("Hey Skydive   /   Settings")
        root.configure(bg="#101822")
        root.resizable(False,False)
        self.serial=0
        self.stop=None
        self.recording=False
        self.round_id=0
        self.busy=False
        self.next_wake=0
        self.samples=[]
        self.live=False
        self.running=False
        self.tested=False
        self.heard=False
        self.paused=PAUSE.exists() and PROFILE.exists()
        self.name=tk.StringVar()
        self.auto=tk.BooleanVar(value=not (BASE/"manual").exists())
        self.msg=tk.StringVar(value="Choose the microphone you use. The meter should move when you speak.")
        self.stat=tk.StringVar(value="SETUP")
        self.training=tk.StringVar()
        try:
            name,self.samples=load_profile(PROFILE)
            self.name.set(name)
            self.running=self.tested=self.heard=True
        except Exception: pass
        body=tk.Frame(root,bg="#101822",padx=24,pady=18)
        body.pack()
        def label(text,row,color="#f2f5fa",size=11,bold=False):
            kw={"textvariable":text} if isinstance(text,tk.StringVar) else {"text":text}
            w=tk.Label(body,bg="#101822",fg=color,font=("Segoe UI",size,"bold" if bold else "normal"),
                       anchor="w",justify="left",wraplength=445,**kw)
            w.grid(row=row,column=0,columnspan=2,sticky="ew",pady=4)
            return w
        def button(text,row,col,action,accent=False):
            w=tk.Button(body,text=text,command=lambda:self.guard(action),font=("Segoe UI",10,"bold"),
                bg="#78e6c5" if accent else "#26384d",fg="#101822" if accent else "#f3f6fa",
                cursor="hand2",relief="flat",padx=8,pady=7,bd=0)
            w.grid(row=row,column=col,sticky="ew",padx=(0,5) if not col else (5,0),pady=5)
            return w
        for col in (0,1): body.columnconfigure(col,minsize=224,weight=1,uniform="col")
        label(self.stat,0,"#78e6c5",9,True)
        label("Hey Skydive",1,size=19,bold=True)
        label("1    Check your microphone",2,bold=True)
        self.combo=ttk.Combobox(body,textvariable=self.name,state="readonly",font=("Segoe UI",10))
        self.combo.grid(row=3,column=0,columnspan=2,sticky="ew",pady=4)
        self.combo.bind("<<ComboboxSelected>>",lambda e:self.change())
        self.meter=ttk.Progressbar(body,maximum=100)
        self.meter.grid(row=4,column=0,columnspan=2,sticky="ew",pady=5)
        label(self.training,5,bold=True)
        button("Learn my voice",6,0,self.train)
        button("Test wake phrase",6,1,self.check)
        label("3    Start voice mode with Ctrl+Shift+Space",7,bold=True)
        label("Close the Skydive bar first. Confirm only if you see the listening waveform.",8,"#bccde0",10)
        button("Test shortcut",9,0,self.test)
        self.confirm_btn=button("Voice started",9,1,self.confirm_voice)
        self.confirm_btn.configure(state="disabled")
        label(self.msg,10,"#78e6c5",10).configure(height=3)
        tk.Checkbutton(body,text="Start at Windows sign-in",variable=self.auto,bg="#101822",
            selectcolor="#26384d",activebackground="#101822",fg="white",activeforeground="white",
            font=("Segoe UI",10)).grid(row=11,columnspan=2,sticky="w")
        self.pause_btn=button("Pause",12,0,self.toggle)
        button("Save and run",12,1,self.save,True)
        label("Ctrl + Alt + Shift + K opens settings. Exit stops listening.",13,"#a7b8cc",9)
        button("Exit",14,0,self.quit)
        button("Hide settings",14,1,self.hide)
        root.protocol("WM_DELETE_WINDOW",self.hide)
        root.update_idletasks()
        root.geometry("+25+"+str(max(0,(root.winfo_screenheight()-root.winfo_reqheight())//2)))
        if self.running and "--background" in sys.argv: root.withdraw()
        self.refresh()
        self.start()
        root.after(50,self.pump)

    def guard(self,fn):
        try: fn()
        except Exception as exc:
            self.busy=False
            self.msg.set(str(exc))
            self.show()

    def refresh(self):
        self.stat.set("PAUSED" if self.paused else ("LISTENING" if self.live and self.running else "SETUP" if not self.running else "CONNECTING"))
        self.training.set(f"2    Learn your wake phrase     {len(self.samples)} / 3")
        self.pause_btn.configure(text="Resume" if self.paused else "Pause")

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def hide(self):
        if self.running:
            self.root.withdraw()
        else:
            self.msg.set("Finish setup before hiding, or choose Exit to stop.")

    def stop_audio(self):
        self.serial+=1
        self.recording=False
        self.live=False
        if self.stop:
            self.stop.set()
            self.stop=None
        self.meter["value"]=0
        self.refresh()

    def start(self):
        self.stop_audio()
        if self.paused: return
        try:
            choices=list(devices())
            self.combo["values"]=choices
            if not self.name.get() and choices: self.name.set(choices[0])
            if self.name.get() not in choices: raise ValueError("Microphone unavailable. Choose a connected microphone.")
            self.stop=threading.Event()
            threading.Thread(target=capture,args=(self.stop,self.serial,self.name.get()),daemon=True).start()
        except Exception as e: self.failed(str(e))

    def failed(self,reason):
        self.stop_audio()
        self.msg.set(reason+" Retrying in 10 seconds.")
        version=self.serial
        self.root.after(10000,lambda:self.start() if version==self.serial else None)

    def change(self):
        self.running=False
        self.samples=[]
        self.heard=False
        self.msg.set("Speak and check the meter, then choose Learn my voice.")
        self.start()

    def toggle(self):
        self.paused=not self.paused
        self.busy=False
        self.next_wake=time.monotonic()+1
        if self.paused: self.stop_audio()
        else: self.start()
        BASE.mkdir(parents=True,exist_ok=True)
        if self.paused: PAUSE.touch()
        else: PAUSE.unlink(missing_ok=True)
        self.msg.set("Microphone paused." if self.paused else "Microphone resumed.")

    def train(self):
        if not self.live: raise ValueError("Resume the microphone and check the meter first.")
        self.samples=[]
        self.running=False
        self.heard=False
        self.recording=True
        self.refresh()
        self.msg.set("Say ‘Hey Skydive’ three times. Leave a full second of silence between phrases.")
        self.round_id+=1
        version=self.round_id
        self.root.after(30000,lambda:self.timeout(version))

    def timeout(self,version):
        if self.round_id==version and self.recording:
            self.recording=False
            self.msg.set("No clear match. Check the meter, select the correct input and try again.")

    def check(self):
        if not self.live or len(self.samples)!=3: raise ValueError("Learn three samples with the microphone on first.")
        self.recording="test"
        self.msg.set("Say ‘Hey Skydive’ now. This test will not open the app.")
        self.round_id+=1
        version=self.round_id
        self.root.after(10000,lambda:self.timeout(version))

    def speech(self,sample):
        if self.recording=="test":
            self.recording=False
            self.heard=match(sample,self.samples)
            self.msg.set("Wake phrase recognized. Now test Ctrl+Shift+Space." if self.heard else "Sound detected, but no match. Try again or relearn your voice.")
        elif self.recording:
            if self.samples and min(score(sample,s) for s in self.samples)>.48:
                self.msg.set("That sounded different. Repeat ‘Hey Skydive’ at your normal pace.")
                return
            self.samples.append(sample)
            self.refresh()
            if len(self.samples)==3:
                self.recording=False
                self.msg.set("Three samples ready. Choose Test wake phrase.")
            else: self.msg.set(f"Captured {len(self.samples)} of 3. Say ‘Hey Skydive’ again.")
        elif self.running and not self.busy and time.monotonic()>self.next_wake and match(sample,self.samples):
            self.activate(False)


    def confirm_voice(self):
        self.tested=True
        self.confirm_btn.configure(state="disabled")
        self.msg.set("Voice test confirmed. End the voice session before saving.")

    def test(self):
        if self.paused: raise ValueError("Resume first.")
        self.activate(True)

    def activate(self,testing):
        if self.busy or self.paused: return
        self.busy=True
        if testing:
            self.tested=False
            self.confirm_btn.configure(state="disabled")
        ticket=object()
        self.activation_ticket=ticket
        startup_deadline=time.monotonic()+20
        launched=False
        observed=None
        ready_at=None
        def attempt():
            nonlocal launched,observed,ready_at
            if self.activation_ticket is not ticket or not self.busy or self.paused: return
            now=time.monotonic()
            hwnd=taskbar_window()
            if not hwnd:
                if now>=startup_deadline:
                    self.busy=False
                    self.msg.set("Skydive did not appear on the taskbar within 20 seconds. Check the app and retry.")
                    self.show()
                    return
                if not launched:
                    launched=True
                    self.msg.set("Starting Skydive on the taskbar…")
                    os.startfile(SKYDIVE_APP)
                observed=ready_at=None
                self.root.after(200,lambda:self.guard(attempt))
                return
            if hwnd!=observed:
                observed=hwnd
                ready_at=now+(1.0 if launched else 0)
            if now<ready_at:
                self.root.after(100,lambda:self.guard(attempt))
                return
            if now>=ready_at+3:
                self.busy=False
                self.msg.set("Shortcut cancelled. Release the keys and try again.")
                return
            if not send_voice_shortcut():
                self.msg.set("Release the keys to start Skydive.")
                self.root.after(60,lambda:self.guard(attempt))
                return
            self.next_wake=time.monotonic()+8
            self.busy=False
            if testing:
                self.msg.set("Ctrl+Shift+Space sent. Select Voice started if Skydive is listening.")
                self.confirm_btn.configure(state="normal")
            else:
                self.msg.set("Sent Ctrl+Shift+Space to start Skydive.")
        attempt()

    def save(self):
        if not self.live or len(self.samples)!=3 or not self.heard or not self.tested:
            raise ValueError("Complete Learn my voice, Test wake phrase and Test shortcut before saving.")
        if self.recording or self.busy: raise ValueError("Wait for the test to finish.")
        save_profile(PROFILE,self.name.get(),self.samples)
        install(self.auto.get())
        if self.auto.get(): (BASE/"manual").unlink(missing_ok=True)
        else: (BASE/"manual").touch()
        PAUSE.unlink(missing_ok=True)
        self.running=True
        self.refresh()
        self.next_wake=time.monotonic()+2
        self.msg.set("Listening for Hey Skydive.")
        self.hide()

    def handle(self,kind,number,data):
        if number and number!=self.serial: return
        if kind=="ready":
            self.live=True
            self.refresh()
            if self.running: self.msg.set("Listening for Hey Skydive.")
        elif kind=="level":
            self.meter["value"]=min(100,25*np.log10(max(1,data)))
        elif kind=="speech": self.speech(data)
        elif kind=="error": self.failed(data)
        elif kind=="show": self.show()
        elif kind=="quit": self.quit()
        elif kind=="pause": self.toggle()
        elif kind=="test": self.test()
        elif kind=="notice":
            self.msg.set(data)
            self.show()

    def pump(self):
        if getattr(self,"closing",False): return
        for _ in range(40):
            try: item=EVENTS.get_nowait()
            except queue.Empty: break
            self.guard(lambda:self.handle(*item))
            if getattr(self,"closing",False): return
        self.root.after(45,self.pump)

    def quit(self):
        self.closing=True
        self.stop_audio()
        h=gui.FindWindow(CLASS,"Hey Skydive")
        if h: gui.PostMessage(h,C.WM_CLOSE,0,0)
        self.root.destroy()

def main():
    ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
    existing=gui.FindWindow(CLASS,"Hey Skydive")
    if existing:
        gui.PostMessage(existing,C.WM_APP+21,0,0)
        return
    lock=win32event.CreateMutex(None,False,r"Local\HeySkydiveLocalApp")
    if api.GetLastError()==183:
        h=gui.FindWindow(CLASS,"Hey Skydive")
        if h: gui.PostMessage(h,C.WM_APP+21,0,0)
        return
    root=tk.Tk()
    root.withdraw()
    root.tk.call("tk","scaling",1.28 if root.winfo_screenheight()<900 else 1.48)
    app=App(root)
    if not (app.running and "--background" in sys.argv): app.show()
    threading.Thread(target=tray,daemon=True).start()
    root.mainloop()

if __name__=="__main__":
    try: main()
    except Exception as exc:
        messagebox.showerror("Hey Skydive",str(exc))

