"""Incus system-container backend for Miracle VM.

This backend does not invoke Docker, QEMU or KVM. Each VPS is an Incus Linux
system container sharing the host kernel. A working Incus daemon and a storage
pool with per-instance quotas are required on the host.
"""
from __future__ import annotations
import asyncio, json, logging, os, re, secrets, shutil, socket, subprocess, time
from dataclasses import dataclass
from typing import Any
from core.docker_manager import VPSRuntimeError, VMState, random_password, random_session_id, SSHX_INSTALL, SSHX_START, SSHX_URL_RE, MARK_RE, GUEST_STATS, banner_install
from core.store import VPS
log = logging.getLogger('miracle.incus')

STATUS_MAP = {'Running':'running','Frozen':'paused','Stopped':'exited','Error':'dead'}

class IncusManager:
    def __init__(self, settings):
        self.settings = settings
        self.binary = os.getenv('INCUS_BIN', 'incus')

    def _run(self, args, timeout=180, check=True):
        binary = shutil.which(self.binary) or self.binary
        try:
            p = subprocess.run([binary, *args], capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as e:
            raise VPSRuntimeError('Incus is not installed. Install and initialize Incus first; Docker and KVM are not used by this backend.') from e
        except subprocess.TimeoutExpired as e:
            raise VPSRuntimeError(f'Incus command timed out after {timeout}s.') from e
        if check and p.returncode:
            msg=(p.stderr or p.stdout or 'no output').strip().splitlines()
            raise VPSRuntimeError('Incus command failed: '+(msg[-1] if msg else 'unknown error'))
        return p

    async def version(self, node=None):
        try:
            output=(await asyncio.to_thread(self._run,['version'],20)).stdout.strip()
            match=re.search(r'Server version:\s*(.+)', output)
            return (match.group(1).strip() if match else output.splitlines()[-1].strip()) or 'unknown'
        except (VPSRuntimeError, IndexError): return 'unavailable'

    async def diagnose(self):
        out=[]
        if not shutil.which(self.binary): return ['Incus executable not found. Install Incus and initialize a storage pool and bridge.']
        p=await asyncio.to_thread(self._run,['info'],20,False)
        if p.returncode: out.append('Incus daemon is unavailable: '+(p.stderr.strip() or p.stdout.strip())[-300:])
        else:
            try:
                info=json.loads((await asyncio.to_thread(self._run,['info','--format','json'],20)).stdout)
                if not info.get('environment',{}).get('server_name'): out.append('Incus daemon returned incomplete host information.')
            except Exception: pass
            out.append('VPS isolation: Incus system containers; shared host kernel (not full VMs).')
            out.append('Disk quotas depend on the configured Incus storage pool; verify pool supports instance root-disk size limits.')
        return out

    async def info(self):
        try:
            p=await asyncio.to_thread(self._run,['info','--format','json'],20)
            data=json.loads(p.stdout); env=data.get('environment',{})
            return {'version':env.get('server_version','unknown'),'server_version':env.get('server_version','unknown'),'running':len([x for x in json.loads((await asyncio.to_thread(self._run,['list','--format','json'],30)).stdout) if x.get('status')=='Running']), 'containers':data.get('resources',{}).get('containers',{}),'driver':data.get('storage',{}).get('driver','Incus storage'),'kvm':False,'engine':'Incus system containers'}
        except Exception as e: return {'version':'unavailable','server_version':'unavailable','running':0,'containers':0,'driver':'unknown','kvm':False,'engine':'Incus system containers','error':str(e)}

    async def node_report(self):
        ver=await self.version(); p=await asyncio.to_thread(self._run,['list','--format','json'],30,False)
        count=0
        if p.returncode==0:
            try: count=len([x for x in json.loads(p.stdout) if str(x.get('name','')).startswith('miracle')])
            except Exception: pass
        return [{'name':'main','label':'Local Incus','remote':'local','endpoint':'local Incus socket','version':ver,'online':ver!='unavailable','containers':count}]

    async def image_status(self):
        # Incus pulls images lazily during launch.
        return {k: False for k in ('debian12','debian13','ubuntu2204','ubuntu2404')}

    async def _call(self,args,timeout=180): return await asyncio.to_thread(self._run,args,timeout)
    def _name(self,vps): return (vps.container or vps.name).lower()
    def _image(self,vps):
        key=(vps.distro or '').lower()
        if 'ubuntu' in key:
            release='24.04' if '24' in key else ('22.04' if '22' in key else '24.04')
            return f'images:ubuntu/{release}'
        release='13' if '13' in key else ('12' if '12' in key else '12')
        return f'images:debian/{release}'

    async def create(self,vps,image=None):
        name=self._name(vps)
        # Clean stale same-name instance before provisioning. Root disk quota is applied at creation.
        await asyncio.to_thread(self._run,['delete',name,'--force'],60,False)
        args=['launch', image if image and image.startswith('images:') else self._image(vps), name,
              '--config',f'limits.memory={int(vps.ram)}MB','--config',f'limits.cpu={int(vps.cores)}',
              '--device','root,size='+str(int(vps.disk))+'GiB']
        await asyncio.to_thread(self._run,args,900)
        # Set root password and hostname using Incus exec; never expose it in command output.
        script="printf '%s\\n' "+_sq('root:'+vps.root_pass)+" | chpasswd; hostname "+_sq(vps.hostname or vps.name)+"; echo "+_sq(vps.hostname or vps.name)+" >/etc/hostname; (command -v systemctl >/dev/null && systemctl enable ssh 2>/dev/null || true); (command -v service >/dev/null && service ssh start 2>/dev/null || true)"
        await self._exec(vps,script,timeout=120)
        return self._image(vps)

    async def resize_resources(self, vps, *, ram: int, cores: int, disk: int):
        """Apply Incus resource limits in place without deleting the root disk."""
        if disk < int(vps.disk):
            raise VPSRuntimeError('Disk shrinking is disabled to protect VPS data. Choose the current disk size or a larger size.')
        name=self._name(vps)
        await self.stop(vps)
        await self._call(['config','set',name,f'limits.memory={int(ram)}MB',f'limits.cpu={int(cores)}'],30)
        if disk > int(vps.disk):
            await self._call(['config','device','override',name,'root',f'size={int(disk)}GiB'],60)
        await self.start(vps)

    async def remove_container(self,vps): await asyncio.to_thread(self._run,['delete',self._name(vps),'--force'],120,False)
    async def delete(self,vps): await self.remove_container(vps)
    async def start(self,vps): await self._call(['start',self._name(vps)])
    async def resume(self,vps):
        p=await self._call(['info',self._name(vps),'--format','json'],30)
        data=json.loads(p.stdout)
        if data.get('status')=='Frozen': await self._call(['unfreeze',self._name(vps)])
        elif data.get('status')!='Running': await self._call(['start',self._name(vps)])
    async def suspend(self,vps):
        p=await self._call(['info',self._name(vps),'--format','json'],30)
        if json.loads(p.stdout).get('status')=='Running': await self._call(['freeze',self._name(vps)])
    async def restart(self,vps): await self._call(['restart',self._name(vps),'--timeout','20'])
    async def stop(self,vps): await asyncio.to_thread(self._run,['stop',self._name(vps),'--timeout','20','--force'],90,False)
    async def probe(self,vps):
        p=await asyncio.to_thread(self._run,['info',self._name(vps),'--format','json'],30,False)
        if p.returncode: return VMState(status='missing',runstate='missing')
        try:
            d=json.loads(p.stdout); status=STATUS_MAP.get(d.get('status'), 'crashed')
            return VMState(status=status,runstate=d.get('status','unknown').lower(),pid=None)
        except Exception: return VMState(status='crashed',runstate='invalid-status')
    async def logs(self,vps,tail=30):
        p=await asyncio.to_thread(self._run,['info',self._name(vps),'--show-log'],30,False)
        return (p.stdout or p.stderr or 'Incus does not expose guest console logs for this container.')[-6000:]
    @staticmethod
    def _port_free(port):
        with socket.socket() as s:
            try: s.bind(('127.0.0.1',port)); return True
            except OSError: return False
    def pick_port(self,used=None):
        used=used or set()
        start=max(20000,int(getattr(self.settings,'ssh_port_base',22000)))
        for port in range(start,start+max(100,int(getattr(self.settings,'port_span',1000)))):
            if port not in used and self._port_free(port): return port
        raise VPSRuntimeError('No free compatibility port available.')
    def pick_pair(self,used=None):
        used=set(used or ())
        a=self.pick_port(used); used.add(a); return a,self.pick_port(used)

    async def ssh_ready(self,vps,timeout=3.0):
        s=await self.probe(vps); return s.status=='running'
    async def _exec(self,vps,script,timeout=180):
        p=await asyncio.to_thread(self._run,['exec',self._name(vps),'--','bash','-lc',script],timeout,False)
        if p.returncode: raise VPSRuntimeError((p.stderr or p.stdout or 'Command failed inside the Incus container.')[-1500:])
        return p.stdout
    async def exec_guest(self,vps,script,timeout=180): return await self._exec(vps,script,timeout)
    async def set_identity(self,vps):
        name=re.sub(r'[^a-zA-Z0-9-]','-',vps.hostname or vps.name).strip('-')[:63] or 'miracle-vps'
        try:
            out=await self._exec(vps,f'hostname {name}; printf %s {name!r} >/etc/hostname; echo MIRACLE_HOSTNAME=$(hostname)',60)
            return 'MIRACLE_HOSTNAME=' in out
        except VPSRuntimeError: return False
    async def guest_os(self,vps):
        try: return (await self._exec(vps,". /etc/os-release; echo \"$PRETTY_NAME\"",30)).strip()[:80]
        except VPSRuntimeError: return ''
    async def guest_stats(self,vps):
        try: out=await self._exec(vps,GUEST_STATS,60)
        except VPSRuntimeError as e: raise VPSRuntimeError(str(e))
        marks={k:v.strip() for k,v in re.findall(r'^MIRACLE_([A-Z0-9_]+)=(.*)$',out,re.M)}
        def n(k,d=0):
            try:return float(marks.get(k,d))
            except:return float(d)
        mt=n('MEM_TOTAL_KB')/1024; ma=n('MEM_AVAIL_KB')/1024
        return {'cpu':n('CPU'),'cores':int(n('CORES',vps.cores)),'ram_total':mt or float(vps.ram),'ram_used':max(0,mt-ma),'swap_total':n('SWAP_TOTAL_KB')/1024,'swap_used':max(0,n('SWAP_TOTAL_KB')-n('SWAP_FREE_KB'))/1024,'disk_total':n('DISK_TOTAL_KB')/1048576 or float(vps.disk),'disk_used':n('DISK_USED_KB')/1048576,'uptime':n('UPTIME'),'load':marks.get('LOAD',''),'kernel':marks.get('KERNEL',''),'os':marks.get('OS',''),'procs':int(n('PROCS'))}
    async def install_banner(self,vps):
        try:return 'MIRACLE_BANNER=ok' in await self._exec(vps,banner_install(vps.hostname or vps.name),120)
        except VPSRuntimeError:return False
    async def ensure_sshx(self,vps):
        try:
            out=await self._exec(vps,SSHX_INSTALL,600)
            marks=dict(re.findall(r'^MIRACLE_([A-Z0-9_]+)=(.*)$',out,re.M))
            return marks.get('SSHX') in ('installed','already-installed'), marks.get('SSHX_BIN','sshx') if marks.get('SSHX') in ('installed','already-installed') else out[-900:]
        except VPSRuntimeError as e:return False,str(e)
    async def install_sshx(self,vps): return (await self.ensure_sshx(vps))[0]
    async def start_session(self,vps,opened_by=0,timeout=300.0):
        state=await self.probe(vps)
        if state.status!='running': raise VPSRuntimeError('VPS is not running. Start or resume it first.')
        sid=random_session_id(); script=SSHX_START.replace('__SID__',sid)
        try: out=await self._exec(vps,script,timeout)
        except VPSRuntimeError as e: raise
        match=SSHX_URL_RE.search(out)
        if not match:
            await asyncio.sleep(3)
            try: out+=await self._exec(vps,f'sleep 2; cat /tmp/miracle-sshx-{sid}.log 2>/dev/null | tail -n 50',20)
            except VPSRuntimeError: pass
            match=SSHX_URL_RE.search(out)
        if not match: raise VPSRuntimeError('SSHX did not publish a URL. Check outbound internet access inside the container and retry >sshx.')
        m=re.search(r'^MIRACLE_PID=(\d+)',out,re.M)
        return sid,match.group(0),int(m.group(1)) if m else 0
    async def session_alive(self,vps,pid):
        if not pid:return False
        try:return 'MIRACLE_ALIVE=1' in await self._exec(vps,f'kill -0 {int(pid)} 2>/dev/null && echo MIRACLE_ALIVE=1 || echo MIRACLE_ALIVE=0',15)
        except VPSRuntimeError:return False
    async def stop_session(self,vps,pid):
        if not pid:return False
        try: await self._exec(vps,f'kill -TERM {int(pid)} 2>/dev/null || true; echo MIRACLE_KILLED=1',15); return True
        except VPSRuntimeError:return False
    async def stop_all_sessions(self,vps,pids):
        for pid in pids: await self.stop_session(vps,pid)

    async def _unused(self,*a,**k): return None

def _sq(s): return "'"+str(s).replace("'","'\\''")+"'"

__all__=['IncusManager','VPSRuntimeError','VMState','random_password','random_session_id']
