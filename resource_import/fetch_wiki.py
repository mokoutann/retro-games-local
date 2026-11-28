"""Fetch the specified public Wiki revisions into the local import directory."""
import json
import re
from pathlib import Path
from hashlib import sha256
import sys
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from formations import wiki_digest


def matching_png(data, row):
    if sha256(data).hexdigest()==row["sha256"]:
        return data
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    # Some mirrors retain Adobe XMP. Keep the original IDAT stream and accept
    # the result only when the entire file matches the known legacy image.
    pos=8
    stripped=bytearray(data[:8])
    while pos+12<=len(data):
        end=pos+12+int.from_bytes(data[pos:pos+4],"big")
        if end>len(data):
            return None
        if not (data[pos+4:pos+8]==b"iTXt" and data[pos+8:end-4].startswith(b"XML:com.adobe.xmp\0")):
            stripped.extend(data[pos:end])
        pos=end
    if sha256(stripped).hexdigest()==row["sha256"]:
        return bytes(stripped)


def fetch_images(root, files):
    dest=root/"资源来源"/"Wiki图片"
    dest.mkdir(parents=True,exist_ok=True)
    guide=(root/"docs/Wiki原图.md").read_text("utf-8")
    urls={m[1]:re.findall(r'原图\]\(<([^>]+)>\)',m[2]) for m in
          re.finditer(r'(?m)^- `([^`]+)`([^\n]+)$',guide)}
    for key,row in files.items():
        if row.get("kind")!="media" or "Wiki" not in row["from"]:
            continue
        path=dest/Path(key).name
        if path.is_file() and sha256(path.read_bytes()).hexdigest()==row["sha256"]:
            continue
        mirrors=list(urls.get(path.name,[]))
        if mirrors and not any("static.wikitide.net/" in url for url in mirrors):
            match=re.search(r"/images/([0-9a-f]/[0-9a-f]{2}/[^/?]+)",mirrors[0])
            if match:
                mirrors.append("https://static.wikitide.net/battlenationswiki/"+match[1])
        for url in mirrors:
            try:
                req=Request(url,headers={"User-Agent":"BattleNationsLocalImporter/1.0"})
                with urlopen(req,timeout=12) as response:
                    data=matching_png(response.read(row["size"]+131072),row)
                if data is not None:
                    path.write_bytes(data)
                    break
            except (OSError,ValueError):
                continue
        else:
            print(f"图片站未返回所需原图：{path.name}。请查看 docs/Wiki原图.md 里的备用链接。",file=sys.stderr)
            return False
    return True


def main():
    root=Path(__file__).resolve().parents[1]
    manifest=json.loads((root/"resource_import/recipes.json").read_bytes())
    pages=manifest["files"]["historical-strikes/BSEncounters.json"]["formations"]["pages"]
    images_ok=fetch_images(root,manifest["files"])
    dest=root/"资源来源"/"Wiki战斗页"
    dest.mkdir(parents=True,exist_ok=True)
    for page_id,row in pages.items():
        path=dest/(page_id+".wiki")
        if path.is_file() and wiki_digest(path.read_text("utf-8-sig"))==row["sha256"]:
            continue
        query=urlencode(dict(action="query",format="json",formatversion=2,prop="revisions",
                             revids=row["revision"],rvprop="content",rvslots="main"))
        url="https://battlenations.fandom.com/api.php?"+query
        request=Request(url,headers={"User-Agent":"BattleNationsLocalImporter/1.0 (offline Wiki reference)"})
        try:
            with urlopen(request,timeout=25) as response:
                data=json.load(response)
            text=data["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]
            if wiki_digest(text)!=row["sha256"]:
                raise ValueError("Wiki 正文校验不符")
        except (URLError,ValueError,KeyError,IndexError,OSError) as error:
            print(f'{row["title"]}：{error}\n已保留先前校验成功的页面。浏览器可访问 '
                  f'https://battlenations.fandom.com/index.php?oldid={row["revision"]}&action=raw '
                  f'并将原始文本存为 {path.name}，或使用兼容 Wiki 源码备份。',file=sys.stderr)
            return 1
        temp=path.with_suffix(".part")
        temp.write_text(text,encoding="utf-8")
        temp.replace(path)
        time.sleep(0.3)
    print(f"已核验 {len(pages)} 张战斗页。")
    if images_ok:
        print("配套资料下载完成。现在请双击「准备客户端.cmd」。")
    return 0 if images_ok else 1


if __name__=="__main__":
    sys.exit(main())
