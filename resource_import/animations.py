"""Convert five Battle Nations animations from the player's installed Steam bundles."""
import json
from pathlib import Path
import struct


def compile_clip(name, frames):
    with_alpha = any(style[0] != 1 for _, _, styles in frames for style in styles)
    vertex = struct.Struct("<hhhhf" if with_alpha else "<hhhh")
    vertices = {}
    frame_data = bytearray()
    xmin = ymin = 32767
    xmax = ymax = -32768
    for transforms, coordinates, styles in frames:
        if len(transforms) != len(coordinates) or len(styles) not in (0, len(transforms)):
            raise ValueError(f"无法读取动作 {name} 的顶点")
        indices = []
        for number, (matrix, uv) in enumerate(zip(transforms, coordinates)):
            a, b, c, d, e, f = matrix
            alpha, blend = styles[number] if styles else (1, 3)
            if blend != 3 or not 0 <= alpha <= 1 or any(len(axis) != 4 for axis in uv):
                raise ValueError(f"动作 {name} 含不支持的绘制参数")
            quad = bytearray()
            for u, v in zip(*uv):
                x = round(32 * (a*u + b*v + c))
                y = round(32 * (d*u + e*v + f))
                quad.extend(vertex.pack(x, y, u, v, *([alpha] if with_alpha else [])))
                xmin, xmax = min(xmin, x), max(xmax, x)
                ymin, ymax = min(ymin, y), max(ymax, y)
            index = vertices.setdefault(bytes(quad), len(vertices)*4)
            indices.extend(index + offset for offset in (0, 1, 2, 0, 2, 3))
        frame_data.extend(struct.pack("<HB", len(indices), 0))
        frame_data.extend(struct.pack(f"<{len(indices)}H", *indices))
    count = len(vertices)*4
    header = struct.pack("<256sHHBB", name.encode(), 0, count, with_alpha, 0)
    bounds = struct.pack("<4hH", xmin, xmax, ymin, ymax, len(frames))
    order = struct.pack(f"<I{len(frames)}H", len(frames), *range(len(frames)))
    return name, count, header + b"".join(vertices) + bounds + frame_data + order


def convert(bundles, stems, output):
    try:
        import UnityPy
        import numpy as np
        from PIL import Image
        try:
            from msgpack import unpackb
        except ImportError:
            from pip._vendor.msgpack import unpackb
    except ImportError as exc:
        raise ValueError("首次从 Steam 转换动作需安装 Python 依赖：py -3 -m pip install UnityPy Pillow numpy msgpack") from exc
    results = {}
    for prefix, suffix in (("timelinesbattle", "_timeline.bytes"), ("texturesbattle", "_texture.png")):
        matches = sorted(bundles.glob(prefix + "_assets*.bundle"))
        if len(matches) != 1:
            raise ValueError(f"Steam 目录中的 {prefix} 资源包数量为 {len(matches)}，请核对版本及目录。")
        env = UnityPy.load(str(matches[0]))
        for key, pointer in env.container.items():
            filename = Path(key).name
            if not filename.endswith(suffix) or filename.removesuffix(suffix) not in stems:
                continue
            stem = filename.removesuffix(suffix)
            obj = pointer.deref()
            if prefix == "timelinesbattle" and obj.type.name == "TextAsset":
                data = obj.read().m_Script
                data = data.encode("utf8", "surrogateescape") if isinstance(data, str) else data
                clips = [compile_clip(k, f[0]) for k, f in unpackb(data, raw=False).items()]
                groups = []
                for clip in sorted(clips, key=lambda item: -item[1]):
                    group = next((g for g in groups if sum(c[1] for c in g) + clip[1] <= 65535), None)
                    if group is None:
                        group = []
                        groups.append(group)
                    group.append(clip)
                results[stem] = len(groups)
                for index, group in enumerate(groups, 1):
                    pack = f"{stem}_local{index}_RAW4444"
                    metadata = dict(allowAutomaticUnload=True, animationNamePrefix=None,
                                    animationNames=[c[0] for c in group], automaticUnloadDelay=0,
                                    duplicateSourceTimeline=False, sourceAnimationPackName=None)
                    (output/(pack+"_Metadata.json")).write_bytes(json.dumps(metadata, separators=(",", ":")).encode())
                    header = struct.pack("<HBHH", 8, 0, len(group), sum(c[1] for c in group))
                    (output/(pack+"_Timeline.bin")).write_bytes(header+b"".join(c[2] for c in group))
            elif prefix == "texturesbattle" and obj.type.name == "Texture2D" and stem in results:
                image = obj.read().image.convert("RGBA")
                w, h = round(image.width/4), round(image.height/4)
                rgba = np.asarray(image.resize((w,h), Image.Resampling.LANCZOS), dtype=np.uint16)
                n = (rgba+8)//17
                packed = (n[:,:,0]<<12) | (n[:,:,1]<<8) | (n[:,:,2]<<4) | n[:,:,3]
                data = struct.pack("<4I", 0, w, h, 4) + packed.astype("<u2").tobytes()
                for index in range(1, results[stem]+1):
                    (output/f"{stem}_local{index}_RAW4444_0.z2raw").write_bytes(data)
        del env
