"""Build the community kit's local game resources from files the player supplies."""
from collections import defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

def candidate_tables(readers):
    for read in readers:
        try:
            yield json.loads(read())
        except (ValueError, UnicodeError):
            continue


def collect_refs(value, visit):
    if isinstance(value, str):
        if not value.isascii() or any(c.isspace() for c in value):
            visit(sha256(canonical(value)).hexdigest(), value)
        return
    if isinstance(value, (dict, list)):
        encoded = canonical(value)
        if len(encoded) >= 128:
            visit(sha256(encoded).hexdigest(), value)
        children = value.values() if isinstance(value, dict) else value
        for child in children:
            collect_refs(child, visit)


def restore(node, refs):
    if isinstance(node, list):
        return [restore(v, refs) for v in node]
    if isinstance(node, dict):
        if set(node) == {"$local"}:
            return refs[node["$local"]]
        return {k:restore(v, refs) for k,v in node.items()}
    return node


def unit_fields(units, selected):
    result = {}
    for unit, data in units.items():
        fields = {"statusEffectImmunities":data.get("statusEffectImmunities", [])}
        if "deathSpawnedUnit" in data:
            fields["deathSpawnedUnit"] = data["deathSpawnedUnit"]
        fields.update({key:data[key] for key in selected.get(unit, ()) if key in data})
        result[unit] = fields
    return result


def valid(path, kind, digest):
    if not path.is_file():
        return False
    data = path.read_bytes()
    if kind == "table":
        try:
            data = canonical(json.loads(data))
        except (ValueError, UnicodeError):
            return False
    return sha256(data).hexdigest() == digest


def bundle_folder(source):
    for path in (source, source/"BattleNations_Data/StreamingAssets/aa/StandaloneWindows64"):
        if path.is_dir() and next(path.glob("timelinesbattle_assets*.bundle"), None):
            return path


def prepare(project, client, supplied=()):
    manifest = json.loads((project/"resource_import/recipes.json").read_bytes())
    targets = manifest["files"]
    missing = {k:v for k,v in targets.items() if not valid(project/k, v["kind"], v["sha256"])}
    if not missing:
        return
    assets = client/"assets"
    sources = [Path(p).resolve() for p in supplied]
    donors = project/"资源来源"
    if donors.is_dir():
        sources.extend(donors.iterdir())
    from setup_client import steam_roots
    import re
    libraries = list(steam_roots())
    for steam in list(libraries):
        catalog = steam/"steamapps/libraryfolders.vdf"
        if catalog.is_file():
            libraries.extend(Path(p.replace("\\\\","\\")) for p in re.findall(
                r'^\s*"path"\s*"([^"]+)"', catalog.read_text("utf-8-sig", errors="replace"), re.MULTILINE))
    steam_candidates = [p/"steamapps/common/BattleNations" for p in libraries]
    bundles = next((b for p in [*sources,*steam_candidates] if (b := bundle_folder(p))), None)
    table_names = {name for row in missing.values() for name in row.get("sources", [])}
    table_names.update(Path(k).name for k,v in missing.items() if v["kind"] == "table")
    for row in missing.values():
        for page_id,p in row.get("formations",{}).get("pages",{}).items():
            table_names.update((page_id+".wiki",p["file"]))
    indexed = defaultdict(list)
    wanted_sizes = {v["size"] for v in missing.values() if v["kind"] == "media"}
    with TemporaryDirectory(dir=project, prefix=".resources-") as temp, ExitStack() as stack:
        stage = Path(temp)
        archives = set()
        def add_archive(path):
            path = path.resolve()
            if path in archives:
                return
            archives.add(path)
            archive = stack.enter_context(ZipFile(path))
            for item in archive.infolist():
                name = Path(item.filename).name
                if path.suffix.lower() == ".xapk" and name.lower().endswith(".obb"):
                    nested = stage/f"source-{len(archives)}-{item.CRC:08x}.obb"
                    with archive.open(item) as inp, nested.open("wb") as out:
                        shutil.copyfileobj(inp, out)
                    add_archive(nested)
                elif not item.is_dir() and (item.file_size in wanted_sizes or name in table_names):
                    indexed[item.file_size].append((name, lambda a=archive, i=item: a.read(i)))
        def add_file(path):
            name = path.name
            if path.suffix.lower() in (".zip", ".obb", ".xapk"):
                add_archive(path)
                return
            size = path.stat().st_size
            if size in wanted_sizes or name in table_names:
                indexed[size].append((name, path.read_bytes))
        for folder in (assets, project/"historical-strikes", project/"boss-backgrounds", project/"player-icons"):
            if folder.is_dir():
                for path in folder.iterdir():
                    if path.is_file() and (path.name in table_names or path.stat().st_size in wanted_sizes):
                        add_file(path)
        for source in dict.fromkeys(sources):
            if source.is_file():
                add_file(source)
            elif source.is_dir() and not bundle_folder(source):
                if source == source.parent:
                    raise ValueError("请选择资源子目录或具体文件。")
                for path in source.rglob("*"):
                    if path.is_file():
                        add_file(path)
            elif not source.exists():
                raise ValueError(f"找不到自备资源：{source}")
        table_sources = defaultdict(list)
        for group in indexed.values():
            for name, read in group:
                if name in table_names:
                    table_sources[name].append(read)
        pending = []
        staged = {}
        stems = set()
        refs_by_source = defaultdict(set)
        for rel, row in missing.items():
            for name in (Path(rel).name, *row.get("sources", [])):
                refs_by_source[name].update(row.get("refs", []))
        loaded_sources = set()
        sounds = set()
        refs = {}
        for relative, row in missing.items():
            output = stage/relative
            output.parent.mkdir(parents=True, exist_ok=True)
            staged[relative] = output
            if row["kind"] == "table":
                # Previous resource packs can supply the complete table directly,
                # including derived 4.8 unit fields. Check the content before
                # asking for original inputs to reconstruct it.
                for value in candidate_tables(table_sources[Path(relative).name]):
                    data = canonical(value)
                    if sha256(data).hexdigest() == row["sha256"]:
                        output.write_bytes(data)
                        break
                if output.exists():
                    continue
                if "formations" in row:
                    from resource_import.formations import restore_formations
                    from itertools import chain
                    tables = candidate_tables(chain.from_iterable(table_sources[name] for name in row["sources"]))
                    pages = ((n,read) for n,reads in table_sources.items() if n.endswith(".wiki") for read in reads)
                    try:
                        values = restore_formations(row["formations"], tables, pages)
                    except ValueError as error:
                        pending.append(str(error))
                    else:
                        output.write_bytes(canonical(values))
                    continue
                if "unitFields" in row:
                    for source in candidate_tables(table_sources["BattleUnits.json"]):
                        if not isinstance(source, dict) or not all(isinstance(v, dict) for v in source.values()):
                            continue
                        values = unit_fields(source, row["unitFields"])
                        data = canonical(values)
                        if sha256(data).hexdigest() == row["sha256"]:
                            output.write_bytes(data)
                            break
                    if not output.exists():
                        pending.append(f"{relative}（4.8 OBB 的 BattleUnits.json）")
                    continue
                for name in dict.fromkeys([Path(relative).name, *row["sources"]]):
                    if name in loaded_sources or all(key in refs for key in row["refs"]):
                        continue
                    needed = refs_by_source[name] - refs.keys()
                    for src in candidate_tables(table_sources[name]):
                        if not needed:
                            break
                        def remember(digest, value):
                            if digest in needed:
                                refs[digest] = value
                                needed.remove(digest)
                        collect_refs(src, remember)
                    loaded_sources.add(name)
                needed = set(row["refs"]) - refs.keys()
                if needed:
                    pending.append(f"{relative}（原始数据来自 {'、'.join(row['sources'])}）")
                    continue
                output.write_bytes(json.dumps(restore(row["recipe"],refs),separators=(",",":")).encode("ascii"))
            else:
                for name, read in indexed[row["size"]]:
                    data = read()
                    if sha256(data).hexdigest() == row["sha256"]:
                        output.write_bytes(data)
                        break
                if not output.exists():
                    if row.get("animation") and bundles:
                        stems.add(row["animation"])
                    elif row.get("sound") and bundles:
                        sounds.add(row["sound"])
                    else:
                        pending.append(f"{relative}（{row['from']}）")
        if pending:
            raise ValueError("请按 README 的安装步骤把以下缺少的文件放入「资源来源」，再双击「准备客户端.cmd」。\n"+"\n".join(pending))
        if stems:
            from resource_import.animations import convert
            convert(bundles, stems, stage/"historical-strikes")
        if sounds:
            from resource_import.audio import convert_sounds
            convert_sounds(bundles, sounds, stage/"historical-strikes")
        for rel, output in staged.items():
            row = missing[rel]
            if not valid(output, row["kind"], row["sha256"]):
                raise ValueError(f"本机生成的 {rel} 与已验证版本不符，请核对所选来源。")
        for rel, output in staged.items():
            path = project/rel
            path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(output, path)
        print(f"已在本机核验全部 {len(targets)} 项资源，本次准备 {len(staged)} 项。")
