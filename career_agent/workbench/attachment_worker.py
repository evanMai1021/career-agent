"""一次性附件解析进程。输入和输出走标准流，资料不写磁盘。"""

import base64
from contextlib import closing
import io
import json
import logging
import math
from pathlib import Path
import sys
import warnings


MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 450_000
MAX_IMAGE_EDGE = 1700
MAX_PIXELS = 24_000_000
IMAGE_FORMATS = {"jpg":"JPEG","jpeg":"JPEG","png":"PNG","webp":"WEBP"}
TEXT_FORMATS = {"txt","md","pdf","docx"}


def to_jpeg(image):
    from PIL import Image, ImageOps
    if image.width * image.height > MAX_PIXELS:
        raise ValueError("image_size")
    result = ImageOps.exif_transpose(image)
    result.thumbnail((MAX_IMAGE_EDGE,MAX_IMAGE_EDGE))
    if result.mode in {"RGBA","LA"} or "transparency" in result.info:
        foreground = result.convert("RGBA")
        background = Image.new("RGB",foreground.size,"white")
        background.paste(foreground,mask=foreground.getchannel("A"))
        result = background
    else:
        result = result.convert("RGB")
    for quality in (83,70,58):
        output = io.BytesIO()
        result.save(output,format="JPEG",quality=quality)
        if output.tell() <= MAX_IMAGE_BYTES:
            return base64.b64encode(output.getvalue()).decode("ascii")
    raise ValueError("image_size")


def render_pages(content, indexes, pages):
    from pypdfium2 import PdfDocument
    with closing(PdfDocument(content)) as pdf:
        if len(pdf) != len(pages):
            raise ValueError("pdf_count")
        for index in indexes:
            with closing(pdf[index]) as page:
                w,h = page.get_size()
                if not all(math.isfinite(value) and value > 0 for value in (w,h)):
                    raise ValueError("pdf_geometry")
                scale = min(2.4,MAX_IMAGE_EDGE/max(w,h))
                with closing(page.render(scale=scale)) as bitmap:
                    pages[index]["image"] = to_jpeg(bitmap.to_pil())


def prepare(content, suffix):
    from career_agent.imports.file_importer import FileImportError, _extract
    if not 0 < len(content) <= MAX_FILE_BYTES:
        raise FileImportError("size")
    if suffix in IMAGE_FORMATS:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with Image.open(io.BytesIO(content),formats=[IMAGE_FORMATS[suffix]]) as image:
            if getattr(image,"n_frames",1) != 1:
                raise ValueError("animated_image")
            return {"pages":[{"location":"图片","text":"","image":to_jpeg(image)}],"warnings":[]}
    if suffix not in TEXT_FORMATS:
        raise FileImportError("type")
    result = _extract(content,"txt" if suffix=="md" else suffix,max_bytes=MAX_FILE_BYTES,allow_empty=suffix=="pdf")
    if suffix == "pdf":
        pages = result["segments"]
        indexes = [index for index,page in enumerate(pages) if not page["text"].strip()]
        if indexes:
            render_pages(content,indexes,pages)
        warnings = ["PDF 按页区分提取文字和扫描图像。带文字的页面请核对是否有未提取的图片或排版。"]
    else:
        pages = [{"location":"正文","text":"\n".join(segment["text"] for segment in result["segments"])}]
        warnings = result["warnings"]
    return {"pages":pages,"warnings":warnings}


def main():
    # 此入口从受控的项目路径运行。文件内容只从标准输入进入。
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from career_agent.imports.file_importer import FileImportError, _memory_limit
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("error",category=UserWarning,module=r"PIL(\.|$)")
    try:
        try:
            job = _memory_limit()
        except Exception:
            raise FileImportError("resource") from None
        result = prepare(sys.stdin.buffer.read(MAX_FILE_BYTES+1),sys.argv[1])
    except ModuleNotFoundError:
        result = {"error":"dependency"}
    except FileImportError as error:
        result = {"error":error.code}
    except MemoryError:
        result = {"error":"resource"}
    except Exception:
        result = {"error":"invalid"}
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
