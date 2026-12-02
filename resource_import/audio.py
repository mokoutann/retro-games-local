"""Read the restored units' original fire sounds from the installed Steam sfx bundle."""
from io import BytesIO
from pathlib import Path
import struct
import wave


def convert_sounds(bundles, stems, output):
    import UnityPy
    matches = sorted(bundles.glob("sfx_assets*.bundle"))
    if len(matches) != 1:
        raise ValueError("请核对现行 Steam 游戏目录中的 sfx 音效资源包。")
    env = UnityPy.load(str(matches[0]))
    missing = set(stems)
    for path, pointer in env.container.items():
        stem = Path(path).stem
        if stem not in missing:
            continue
        samples = pointer.deref().read().samples
        wav = samples.get(stem+".wav")
        if not wav:
            raise ValueError("无法解码 Steam 音效 "+stem)
        with wave.open(BytesIO(wav)) as source:
            channels, width, rate, frames = source.getparams()[:4]
            pcm = source.readframes(frames)
        if width != 2 or len(pcm) != frames * channels * width or not any(pcm):
            raise ValueError("音效没有有效的 16 位 PCM 数据："+stem)
        # CAF's linear-PCM flags use bit 1 for little endian. Windows reads the WAV sibling.
        fmt = struct.pack(">d4sIIIII",rate,b"lpcm",2,width*channels,1,channels,width*8)
        caf = b"caff\x00\x01\x00\x00desc"+struct.pack(">Q",len(fmt))+fmt
        caf += b"data"+struct.pack(">Q",len(pcm)+4)+bytes(4)+pcm
        (output/(stem+".caf")).write_bytes(caf)
        (output/(stem+".caf.wav")).write_bytes(wav)
        missing.remove(stem)
    if missing:
        raise ValueError("当前 Steam 包缺少音效："+"、".join(sorted(missing)))
