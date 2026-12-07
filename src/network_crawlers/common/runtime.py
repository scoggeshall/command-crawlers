"""Native SSH/serial transport and terminal stream handling."""
from __future__ import annotations
import argparse, getpass, os, re, sys, time, threading
from pathlib import Path

def build_parser():
    p=argparse.ArgumentParser(description="Network device crawler")
    p.add_argument("--transport",choices=("ssh","serial"),default=os.getenv("CRAWLER_TRANSPORT","ssh"))
    p.add_argument("--host",default=os.getenv("CRAWLER_HOST"))
    p.add_argument("--port",type=int,default=None)
    p.add_argument("--username",default=os.getenv("CRAWLER_USERNAME"))
    p.add_argument("--password",default=os.getenv("CRAWLER_PASSWORD"))
    p.add_argument("--key",default=os.getenv("CRAWLER_SSH_KEY"))
    p.add_argument("--trust-new-host-key",action="store_true")
    p.add_argument("--device",default=os.getenv("CRAWLER_SERIAL_PORT"))
    p.add_argument("--baud",type=int,default=int(os.getenv("CRAWLER_BAUD","9600")))
    p.add_argument("--data-bits",type=int,default=8)
    p.add_argument("--parity",choices=("N","E","O"),default="N")
    p.add_argument("--stop-bits",type=float,choices=(1,2),default=1)
    p.add_argument("--output-dir",default=os.getenv("CRAWLER_OUTPUT_DIR",""))
    p.add_argument("--yes",action="store_true")
    p.add_argument("--connect-timeout",type=float,default=15)
    p.add_argument("--read-timeout",type=float,default=.15)
    return p
ARGS=build_parser().parse_known_args()[0]

def notify(message,title="Crawler"):
    print(f"\n[{title}]\n{message}")

def confirm_prompt(message,title="Crawler",default="",*unused):
    notify(message,title)
    if ARGS.yes:
        m=re.search(r"Type\s+([A-Z0-9_-]+)\s+to continue",str(message),re.I)
        return m.group(1).upper() if m else str(default)
    try: return input("Confirmation: ")
    except EOFError: return None

class NativeTerminal:
    """A stream-oriented terminal backed by Paramiko or pySerial."""
    def __init__(self,args):
        self.args=args; self.connected=False; self._channel=None; self._client=None
        self._serial=None; self._buffer=""; self._last_rx=time.monotonic()
        self.log_path=""; self.logging=False; self._log=None
        self.rows=1000; self.columns=240
    def connect(self):
        if self.args.transport=="ssh":
            if not self.args.host: raise SystemExit("SSH requires --host or CRAWLER_HOST.")
            try: import paramiko
            except ImportError as e: raise SystemExit("Install SSH support: python -m pip install paramiko") from e
            username=self.args.username or input("SSH username: ")
            password=self.args.password
            if password is None and not self.args.key: password=getpass.getpass("SSH password: ")
            self._client=paramiko.SSHClient(); self._client.load_system_host_keys()
            self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy() if self.args.trust_new_host_key else paramiko.RejectPolicy())
            self._client.connect(self.args.host,port=self.args.port or 22,username=username,password=password,
                key_filename=self.args.key,timeout=self.args.connect_timeout,
                look_for_keys=not bool(self.args.key),allow_agent=not bool(self.args.key))
            self._channel=self._client.invoke_shell(width=self.columns,height=self.rows)
            self._channel.settimeout(self.args.read_timeout)
        else:
            if not self.args.device: raise SystemExit("Serial requires --device or CRAWLER_SERIAL_PORT.")
            try: import serial
            except ImportError as e: raise SystemExit("Install serial support: python -m pip install pyserial") from e
            self._serial=serial.Serial(self.args.device,self.args.baud,bytesize=self.args.data_bits,
                parity=self.args.parity,stopbits=self.args.stop_bits,timeout=self.args.read_timeout,write_timeout=5)
        self.connected=True
        self.pause(1200)
    def _read_once(self):
        if not self.connected: return b""
        try:
            if self._channel is not None:
                if self._channel.recv_ready(): return self._channel.recv(65535)
                if not self._channel.active: self.connected=False
                return b""
            n=self._serial.in_waiting
            return self._serial.read(min(max(n,1),65535)) if n else b""
        except Exception:
            self.connected=False
            raise
    def _pump(self,seconds=0):
        deadline=time.monotonic()+max(0,seconds)
        while time.monotonic()<deadline:
            data=self._read_once()
            if data:
                decoded=data.decode("utf-8",errors="replace")
                self._buffer+=decoded; self._last_rx=time.monotonic()
                if self.logging and self._log:
                    self._log.write(decoded); self._log.flush()
                if len(self._buffer)>2_000_000: self._buffer=self._buffer[-1_000_000:]
            else: time.sleep(min(.025,max(0,deadline-time.monotonic())))
    def send(self,data):
        if not self.connected: raise ConnectionError("Device is disconnected")
        payload=data.encode() if isinstance(data,str) else data
        if self._channel is not None: self._channel.send(payload)
        else: self._serial.write(payload)
    def pause(self,milliseconds):
        self._pump(max(0,float(milliseconds))/1000)
    def wait_for_idle(self,quiet_seconds=1.0):
        last=self._last_rx; deadline=time.monotonic()+max(.1,float(quiet_seconds))
        while time.monotonic()<deadline:
            self._pump(min(.08,max(0,deadline-time.monotonic())))
            if self._last_rx!=last:
                last=self._last_rx; deadline=time.monotonic()+max(.1,float(quiet_seconds))
        return True
    @property
    def text(self):
        return re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))","",self._buffer)
    @property
    def lines(self): return self.text.replace("\r\n","\n").replace("\r","\n").splitlines()
    @property
    def current_row(self): return max(1,len(self.lines))
    @property
    def current_column(self): return len(self.lines[-1])+1 if self.lines else 1
    def extract_line(self,row,start_col,end_row,end_col):
        lines=self.lines
        if not lines: return ""
        idx=max(0,min(len(lines)-1,int(row)-1))
        line=lines[idx]
        start=max(0,int(start_col)-1)
        end=max(start,int(end_col))
        return line[start:end]
    def start_log(self):
        if self.logging: return
        if not self.log_path: raise RuntimeError("Set log_path before starting output capture")
        Path(self.log_path).parent.mkdir(parents=True,exist_ok=True)
        self._log=open(self.log_path,"a",encoding="utf-8",errors="replace")
        self.logging=True
    def stop_log(self):
        self.logging=False
        if self._log: self._log.flush(); self._log.close(); self._log=None
    def close(self):
        self.stop_log()
        try:
            if self._channel is not None: self._channel.close()
            if self._client is not None: self._client.close()
            if self._serial is not None: self._serial.close()
        finally: self.connected=False


def project_output(*parts):
    """Return a path under the repository's outputs directory."""
    if ARGS.output_dir:
        return str(Path(ARGS.output_dir).joinpath(*parts))
    project_root=Path(__file__).resolve().parents[3]
    return str(project_root.joinpath("outputs", *parts))

def set_args(args):
    """Set runtime options when a GUI or another Python caller starts a crawler."""
    global ARGS
    ARGS = args
