#!/usr/bin/env python3
"""Reapply traversal-only ACL before startup if Hermes normalized its home to 0700."""
import os
import subprocess

container = os.environ.get('HERMES_CONTAINER', 'hermes')
code = '''
import os,struct,pathlib
p=pathlib.Path('/opt/data')
uid=HOST_UID
try: raw=os.getxattr(p,'system.posix_acl_access')
except OSError: raw=None
backup=p/'host-bridge-parent-acl.before'
if not backup.exists(): backup.write_bytes(raw or b'none')
if raw:
 entries=[struct.unpack('<HHI',raw[i:i+8]) for i in range(4,len(raw),8)]
else:
 mode=p.stat().st_mode
 entries=[(1,(mode>>6)&7,0xffffffff),(4,(mode>>3)&7,0xffffffff),(32,mode&7,0xffffffff)]
entry=next((e for e in entries if e[0]==2 and e[2]==uid),None)
if entry and entry[1]!=1: raise SystemExit('Existing host ACL is broader; inspect before changing.')
if not entry: entries.append((2,1,uid))
mask=next((e for e in entries if e[0]==16),None)
entries=[(t,(perm|1) if t==16 else perm,i) for t,perm,i in entries]
if not mask:
 group=next(e[1] for e in entries if e[0]==4)
 entries.append((16,group|1,0xffffffff))
entries.sort(key=lambda e:(e[0],e[2]))
os.setxattr(p,'system.posix_acl_access',struct.pack('<I',2)+b''.join(struct.pack('<HHI',*e) for e in entries))
'''.replace('HOST_UID', str(os.getuid()))
subprocess.run(['docker', 'exec', '-i', '-u', '0', container, 'python3', '-'], input=code.encode(), check=True)
