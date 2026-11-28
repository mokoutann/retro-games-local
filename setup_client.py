"""Import Battle Nations 4.7.1 game files from a Windows Steam depot or its ZIP."""
import argparse
import os
from pathlib import Path,PurePosixPath
import plistlib
import re
import runpy
import shutil
from tempfile import TemporaryDirectory
import zipfile
from xml.parsers.expat import ExpatError

from client_paths import GAME_ALIAS, ROOT, backup_directory, client_directory, remember_client
from chinese import install


REQUIRED=("assets/cachedInitialSwap_LandLayout_1.json","assets/cachedInitialSwap_LandLayout_2.json",
          "assets/cachedInitialSwap_LandLayout_3.json","assets/MainBundleInfo.plist","assets/BattleUnits.json",
          "assets/z2manifest.json","assets/BattleNations_zh-Hans.json","assets/BattleNations_en.json",
          "assets/Extra_zh-Hans.json","assets/Delta_zh-Hans.json","assets/ukai.ttf","assets/Missions.json",
          "assets/BattleEncounters.json","assets/CoopBossEventConfig.json","assets/LandLayout_1.json",
          "assets/LandLayout_2.json","assets/LandLayout_3.json","bin/battlenations.exe","bin/steam_api.dll")


def validate(folder):
    missing=[name for name in REQUIRED if not (folder/name).is_file()]
    if missing:raise ValueError("缺少 4.7.1 客户端文件："+", ".join(missing))
    try:
        version = plistlib.loads((folder/"assets/MainBundleInfo.plist").read_bytes()).get("CFBundleVersion")
    except (ValueError, plistlib.InvalidFileException, ExpatError) as exc:
        raise ValueError("无法识别客户端版本，请等 Steam 下载完成后再选择旧 Z2 版目录。") from exc
    if version != "4.7.1":
        raise ValueError(f"需要旧 Z2 客户端 4.7.1，所选版本为 {version or '未知'}。")


APP = "app_251670"
DEPOT = "depot_251671"


def depot_folder(source):
    if not source.is_dir():
        raise ValueError(f"没有找到文件夹：{source}")
    paths = (source, source/DEPOT, source/APP/DEPOT, source/"content"/APP/DEPOT,
             source/"steamapps/content"/APP/DEPOT)
    for candidate in paths:
        if (candidate/"bin/battlenations.exe").is_file():
            validate(candidate)
            return candidate.resolve()
    # Retain support for manually extracted archives inside a wrapper folder.
    if source.parent != source and source.name.lower() not in ("steam", "steamapps", "content", APP, DEPOT):
        for executable in source.rglob("bin/battlenations.exe"):
            candidate = executable.parent.parent
            validate(candidate)
            return candidate.resolve()
    raise ValueError("未找到完整客户端。请在 Steam 下载完成后选择 steamapps\\content\\app_251670\\depot_251671（内有 bin 和 assets）。")


def steam_roots():
    roots = []
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                roots.append(Path(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            pass
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(variable):
            roots.append(Path(os.environ[variable])/"Steam")
    return roots


def find_depots(roots):
    libraries = list(roots)
    for root in roots:
        try:
            catalog = (root/"steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        for path in re.findall(r'^\s*"path"\s*"([^"]+)"', catalog, re.MULTILINE | re.IGNORECASE):
            libraries.append(Path(path.replace("\\\\", "\\")))
    found = []
    for library in libraries:
        candidate = library/"steamapps/content"/APP/DEPOT
        try:
            validate(candidate)
        except (ValueError, OSError):
            continue
        if candidate.resolve() not in found:
            found.append(candidate.resolve())
    return found


def import_client(source,destination):
    if source.is_dir():
        root=depot_folder(source)
        for name in ("bin","assets"):
            shutil.copytree(root/name,destination/name,ignore=shutil.ignore_patterns("*.log","*.dmp"))
        return
    if not source.is_file() or not zipfile.is_zipfile(source):
        raise ValueError("请选择下载完成的 depot_251671 文件夹；单独的 .patch 文件不能用作客户端。也可选择原版 ZIP。")
    with zipfile.ZipFile(source) as z:
        suffix="bin/battlenations.exe"
        prefix=next((n[:-len(suffix)] for n in z.namelist() if n.endswith(suffix)),None)
        if prefix is None:raise ValueError("请选择原版 Steam 客户端 ZIP，而非整个聊天资料包")
        for item in z.infolist():
            if item.is_dir() or not item.filename.startswith(prefix):continue
            rel=PurePosixPath(item.filename[len(prefix):])
            if not rel.parts or rel.parts[0] not in ("assets","bin"):continue
            if any(v in (".","..") or ":" in v or "\\" in v for v in rel.parts):raise ValueError("无效归档路径")
            if rel.suffix.lower() in (".log",".dmp"):continue
            path=destination.joinpath(*rel.parts).resolve()
            if not path.is_relative_to(destination.resolve()):raise ValueError("无效归档路径")
            path.parent.mkdir(parents=True,exist_ok=True)
            with z.open(item) as stream,path.open("wb") as f:shutil.copyfileobj(stream,f)
    validate(destination)


def existing_game(alias):
    try:
        alias.lstat()
    except FileNotFoundError:
        return None
    if not alias.is_dir():
        raise ValueError(f"{alias} 已被占用或联接已失效（目标 {alias.resolve()}）。请修复该路径后重试。")
    try:
        validate(alias)
    except (ValueError, OSError) as exc:
        raise ValueError(f"{alias} 指向 {alias.resolve()}，无法使用：{exc} 请检查此目录后重试。") from exc
    return alias.resolve(strict=True)


def select_installation(source, project, alias):
    existing = existing_game(alias)
    if existing is not None:
        print(f"使用已有安装：{alias} → {existing}")
        return existing
    previous = client_directory(project)
    if source is None and previous.is_dir():
        source = previous
    if source is None:
        candidates = find_depots(steam_roots())
        source = candidates[0] if len(candidates) == 1 else choose_source(candidates)
    if source is None:
        return None
    if source.is_dir():
        client = depot_folder(source)
    else:
        client = project/"client"
        with TemporaryDirectory(dir=project, prefix=".bn-import-") as stage:
            extracted = Path(stage)/"client"
            import_client(source, extracted)
            if os.path.lexists(client):
                raise ValueError(f"{client} 已存在。请直接选择已有客户端文件夹，或将增量包解压到新目录。")
            extracted.rename(client)
    import _winapi
    try:
        _winapi.CreateJunction(str(client.resolve()), str(alias))
    except OSError as exc:
        if not (alias.is_dir() and alias.samefile(client)):
            raise ValueError(f"无法创建目录联接 {alias} → {client}：{exc}") from exc
    print(f"使用游戏目录：{alias} → {client}")
    return client.resolve()


def backup_config(client, project):
    backups = backup_directory(client, project)/"original-depot"
    if backups.exists():
        return backups
    backups.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=backups.parent, prefix=".depot-backup-") as stage:
        snapshot = Path(stage)/"original-depot"
        snapshot.mkdir()
        for relative in ("assets/MainBundleInfo.plist", "assets/SoloActivityNames.json",
                         "assets/(null).json", "assets/null.json",
                         "bin/OpenAL32.dll", "bin/wrap_oal.dll"):
            original = client/relative
            if original.is_file():
                target = snapshot/relative
                target.parent.mkdir(exist_ok=True)
                shutil.copy2(original, target)
        snapshot.rename(backups)
    return backups


def setup(source=None,openal=None,*,alias=None,resource_sources=()):
    alias = GAME_ALIAS if alias is None else alias
    if openal and not (openal/"OpenAL32.dll").is_file():
        raise ValueError("OpenAL 目录缺少 32 位 OpenAL32.dll")
    client = select_installation(source, ROOT, alias)
    if client is None:
        return
    if (ROOT/"resource_import/recipes.json").is_file():
        from resource_import.prepare import prepare
        prepare(ROOT, client, resource_sources)
    backups = backup_config(client, ROOT)
    print(f"原文件备份目录：{backups.parent}")
    if openal:
        for n in ("OpenAL32.dll","wrap_oal.dll"):
            if (openal/n).is_file() and (openal/n).resolve()!=(client/"bin"/n).resolve():
                shutil.copy2(openal/n,client/"bin"/n)
    for name in ("main","cache","logs"):(client/"Z2"/name).mkdir(parents=True,exist_ok=True)
    defaults=client/"Z2"/"main"/"z2UserDefaults.json"
    if not defaults.exists():defaults.write_text('{"language":"en","locale":"en","fullscreen":false}',encoding="ascii")
    from play import set_endpoint
    from solo_server import STATE, URL, read_json, prepare_layout_aliases
    set_endpoint(URL, client)
    install(client=client)
    runpy.run_path(str(ROOT/"activity_names.py"), init_globals={"assets": client/"assets"})
    save=STATE/"profile.json"
    prepare_layout_aliases(read_json(save)["layout"] if save.exists() else "LandLayout_1", client/"assets")
    remember_client(client, ROOT)
    print("资源、中文和本机地址已就绪。房主可运行 python solo_server.py，玩家可运行 python play.py。")
    system=Path(os.environ.get("WINDIR","C:/Windows"))
    if os.name=="nt" and not any((p/"OpenAL32.dll").is_file() for p in (client/"bin",system/"SysWOW64",system/"System32")):
        print("运行 Windows 客户端前还需要 32 位 OpenAL。请看 README 的声音运行库步骤。")


def choose_source(candidates):
    import tkinter as tk
    from tkinter import filedialog, ttk

    window = tk.Tk()
    window.title("准备 Battle Nations 4.7.1 客户端")
    frame = ttk.Frame(window, padding=16)
    frame.pack(fill="both", expand=True)
    selected = None

    def select(path):
        nonlocal selected
        if path:
            selected = Path(path)
            window.destroy()

    ttk.Label(frame, text="在 Steam 下载旧 Z2 版后，选择 depot_251671 文件夹。").pack(anchor="w", pady=4)
    ttk.Label(frame, text=r"默认位置：Steam\steamapps\content\app_251670\depot_251671").pack(anchor="w", pady=4)
    for candidate in candidates:
        ttk.Button(frame, text=f"使用检测到的目录：{candidate}",
                   command=lambda p=candidate: select(p)).pack(fill="x", pady=3)
    ttk.Button(frame, text="选择 Steam 下载的文件夹…",
               command=lambda: select(filedialog.askdirectory(parent=window, mustexist=True,
                       title="选择 depot_251671 或其上级 app_251670"))).pack(fill="x", pady=4)
    ttk.Button(frame, text="选择已有的原版 ZIP…",
               command=lambda: select(filedialog.askopenfilename(parent=window, title="选择旧 Z2 客户端 ZIP",
                       filetypes=[("客户端 ZIP", "*.zip")]))).pack(fill="x", pady=4)
    window.mainloop()
    return selected


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path,nargs="?",help="原版 4.7.1 安装目录或 ZIP")
    parser.add_argument("--openal-dir",type=Path)
    parser.add_argument("--resource-source", type=Path, action="append", default=[],
                        help="可重复指定 OBB/XAPK、Wiki 备份或 Steam 游戏目录")
    parser.add_argument("--use-linked-depot", action="store_true", help=argparse.SUPPRESS)
    args=parser.parse_args()
    try:
        setup(args.source, args.openal_dir, resource_sources=args.resource_source)
    except (ValueError,OSError,zipfile.BadZipFile) as exc:
        raise SystemExit("准备失败："+str(exc)) from exc


if __name__=="__main__":
    main()
