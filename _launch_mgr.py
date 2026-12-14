import subprocess, time
p = subprocess.Popen(["python", "server.py"], cwd=r"C:\ai\loom-gui",
                     stdout=open(r"C:\ai\loom-gui\logs\manager.out", "ab"),
                     stderr=subprocess.STDOUT,
                     creationflags=0x00000008 | 0x00000200 | 0x00000040)
time.sleep(3)
print("pid", p.pid)
