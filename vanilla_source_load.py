"""Shared lightweight UGK pacing. No fixed in-flight count or call quota.

All workers for this Windows user/UGK exchange three timing fields and a
pressure signal under a short byte-range lock. No lock is held during sleep
for pacing or inside network transport. State contains no requests/results.
"""
# Ported into DairyAnalytics Vanilla from the project's earlier shared
# implementation so this application does not import Python code from a
# neighboring checkout. The on-disk pacing protocol remains shared between
# local DairyAnalytics workers to preserve cross-process load protection.
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from uuid import uuid4
import json
import os


class GuardError(RuntimeError):
    """A safe, code-only stop condition for source access or pacing."""

_SHARED_NAME="ugk-source-load-v1"
_PRESSURE={"http_429":(4.0,1.0),"http_5xx":(3.0,.75),"network":(5.0,1.0)}

def retry_after_seconds(header, now=None):
    if not isinstance(header,str):return None
    h=header.strip()
    if h.isascii() and h.isdecimal() and len(h)<=8:
        return float(int(h))
    try:
        until=parsedate_to_datetime(h)
        if until.tzinfo is None:return None
        return max(0.0,(until-(now or datetime.now(timezone.utc))).total_seconds())
    except (ValueError,TypeError,OverflowError):
        return None

class _CrossProcessLock:
    def __init__(self,path,clock,sleeper):
        self.path=path
        self.clock=clock
        self.sleeper=sleeper

    def _try(self,file):
        file.seek(0)
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)

    def _release(self,file):
        file.seek(0)
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(file.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(file,fcntl.LOCK_UN)

    @contextmanager
    def acquire(self,deadline):
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            file=self.path.open("a+b")
        except OSError:
            raise GuardError("UGK_SOURCE_PACER_STATE_UNAVAILABLE") from None
        with file:
            while True:
                left=deadline-self.clock()
                if left<=0:
                    raise GuardError("UGK_SOURCE_PACER_LOCK_DEADLINE")
                try:
                    self._try(file)
                    break
                except OSError:
                    self.sleeper(min(.02,left))
            try:
                yield
            finally:
                self._release(file)

def _default(now,interval):
    return {"updated":now,"next":0.0,"cooldown":0.0,"interval":interval,"strikes":0}

class SourceLoadPolicy:
    def __init__(self,profile_dir,*,minimum_interval=.25,clock=monotonic,sleeper=sleep):
        if not isfinite(minimum_interval) or not .1<=minimum_interval<=2:
            raise ValueError("invalid UGK pacing interval")
        self.interval=float(minimum_interval)
        self.clock=clock
        self.sleeper=sleeper
        root=Path(profile_dir)
        self._file=root/(_SHARED_NAME+".json")
        self._lock=_CrossProcessLock(root/(_SHARED_NAME+".lck"),clock,sleeper)
        self._metric=Lock()
        self._changed=0
        self._backoffs=0
        self._delayed=0
        self._waiting=0.0
        self._last_delay=0.0
        self._max_interval=self.interval
        self._last_cooldown=0.0

    def _read(self,now):
        try:
            raw=self._file.read_bytes()
            if len(raw)>1024:
                raise ValueError()
            d=json.loads(raw)
            if set(d)!={"updated","next","cooldown","interval","strikes"}:
                raise ValueError()
            if any(type(d[x]) not in (int,float) or not isfinite(d[x]) or d[x]<0
                   for x in ("updated","next","cooldown","interval")):
                raise ValueError()
            if type(d["strikes"]) is not int or not 0<=d["strikes"]<=8 or not .1<=d["interval"]<=2.1:
                raise ValueError()
        except FileNotFoundError:
            return _default(now,self.interval)
        except (OSError,ValueError,TypeError):
            raise GuardError("UGK_SOURCE_PACER_STATE_UNAVAILABLE") from None
        # Public monotonic clock is shared by processes on this boot. A reboot
        # (or long-idle stale file) should not carry forward ages from another boot.
        if now<d["updated"]-1 or (now-d["updated"]>3600 and d["cooldown"]<=now):
            return _default(now,self.interval)
        if d["next"]>now+4 or d["cooldown"]>now+604801:
            raise GuardError("UGK_SOURCE_PACER_STATE_UNAVAILABLE")
        return d

    def _write(self,value):
        temp=self._file.with_name(self._file.name+"."+uuid4().hex+".tmp")
        try:
            temp.write_text(json.dumps(value,separators=(",",":"),allow_nan=False),encoding="ascii")
            os.replace(temp,self._file)
        except OSError:
            raise GuardError("UGK_SOURCE_PACER_STATE_UNAVAILABLE") from None
        finally:
            try:temp.unlink(missing_ok=True)
            except OSError:pass

    def before(self,deadline):
        start=self.clock()
        while True:
            if self.clock()>=deadline:
                raise GuardError("UGK_DEADLINE")
            delay=0.0
            with self._lock.acquire(min(deadline,self.clock()+1.0)):
                now=self.clock()
                if now>=deadline:
                    raise GuardError("UGK_DEADLINE")
                d=self._read(now)
                earliest=max(d["next"],d["cooldown"])
                delay=earliest-now
                if delay<=0:
                    spacing=max(self.interval,d["interval"])
                    d.update(updated=now,next=now+spacing)
                    self._write(d)
                    with self._metric:
                        self._changed+=1
                        self._last_delay=max(0.0,self.clock()-start)
                        self._waiting+=self._last_delay
                        self._max_interval=max(self._max_interval,spacing)
                        self._last_cooldown=max(0.0,d["cooldown"]-now)
                    return
                if earliest>=deadline:
                    raise GuardError("UGK_SOURCE_COOLDOWN" if d["cooldown"]>=earliest else "UGK_DEADLINE")
            # Another process can publish pressure while this one is waiting.
            # Do not hold the file lock during any sleep or network call.
            with self._metric:self._delayed+=1
            self.sleeper(min(delay,.25))

    def observe(self,outcome="ok",*,elapsed=0.0,retry_after=None):
        now=self.clock()
        # Successful low-latency requests need not emit a write in the common
        # case. A reported failure/cooldown is never cleared by an overlapping
        # fast completion from another worker.
        with self._lock.acquire(now+1):
            now=self.clock()
            d=self._read(now)
            if outcome in _PRESSURE:
                base,bump=_PRESSURE[outcome]
                strikes=min(8,d["strikes"]+1)
                delay=min(60.0,base*(2**(strikes-1)))
                if type(retry_after) in (int,float) and isfinite(retry_after) and retry_after>=0:
                    delay=max(delay,min(float(retry_after),604800.0))
                d.update(updated=now,cooldown=max(d["cooldown"],now+delay),interval=max(d["interval"],bump),strikes=strikes)
                self._write(d)
                with self._metric:
                    self._backoffs+=1
                    self._last_cooldown=max(0.0,d["cooldown"]-now)
                    self._max_interval=max(self._max_interval,d["interval"])
                return
            if outcome!="ok" or now<d["cooldown"]:
                return
            if elapsed>=2 and isfinite(elapsed):
                d.update(updated=now,interval=max(d["interval"],min(2.0,elapsed/3)),
                         next=max(d["next"],now+min(2.0,elapsed/3)))
                self._write(d)
                with self._metric:self._max_interval=max(self._max_interval,d["interval"])
            elif elapsed<1 and (d["strikes"] or d["interval"]>self.interval):
                d.update(updated=now,strikes=max(0,d["strikes"]-1),interval=max(self.interval,d["interval"]*.8))
                self._write(d)

    def snapshot(self):
        with self._metric:
            return {"starts":self._changed,"delayed_waits":self._delayed,"backoffs":self._backoffs,
                    "wait_seconds":round(self._waiting,3),"latest_wait_seconds":round(self._last_delay,3),
                    "max_interval_seconds":round(self._max_interval,3),"latest_cooldown_seconds":round(self._last_cooldown,3)}
