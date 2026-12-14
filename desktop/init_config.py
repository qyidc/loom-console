# -*- coding: utf-8 -*-
"""安装时生成默认 config.json（已存在则不动）。

用法：python init_config.py <安装目录>
"""
import json
import os
import sys
import glob

def main():
    base = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    appdir = os.path.join(base, "app")
    cfg_path = os.path.join(appdir, "config.json")
    if os.path.exists(cfg_path):
        print("config exists, keep")
        return 0

    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
    pkg_dirs = [os.path.join(home, ".cache", "huggingface", "hub")]
    dev_pkgs = r"C:\ai\loom-gui\packages"
    if os.path.isdir(dev_pkgs):
        pkg_dirs.append(dev_pkgs)

    loom_dir = ""
    rel = sorted(glob.glob(os.path.join(home, ".cache", "lemonade", "bin", "loom", "releases", "*")))
    for d in reversed(rel):
        if os.path.isfile(os.path.join(d, "loom-serve.exe")):
            loom_dir = d
            break

    cfg = {
        "lang": "zh",
        "manager_port": 8788,
        "serve_port": 18080,
        "device": "rdna://0",
        "default_engine": "loom",
        "llama_server": "",
        "repo": "modelscope",
        "package_dirs": pkg_dirs,
        "generated_dir": os.path.join(local, "LoomConsole", "packages"),
        "templates_dir": os.path.join(appdir, "kernels", "templates"),
        "loom_dir": loom_dir,
    }
    os.makedirs(cfg["generated_dir"], exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print("config written:", cfg_path)
    return 0

if __name__ == "__main__":
    sys.exit(main())
