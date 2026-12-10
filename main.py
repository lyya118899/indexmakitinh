import io
import os
import tempfile
import zipfile

import UnityPy
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

app = FastAPI(title="Unity3D iOS ASTC Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

ALLOWED_BLOCKS = {"4x4", "6x6", "8x8", "12x12"}

ASTC_FORMAT_MAP = {
    "4x4": getattr(UnityPy.enums.TextureFormat, "ASTC_RGB_4x4", None)
    or getattr(UnityPy.enums.TextureFormat, "ASTC_4x4", None),
    "6x6": getattr(UnityPy.enums.TextureFormat, "ASTC_RGB_6x6", None)
    or getattr(UnityPy.enums.TextureFormat, "ASTC_6x6", None),
    "8x8": getattr(UnityPy.enums.TextureFormat, "ASTC_RGB_8x8", None)
    or getattr(UnityPy.enums.TextureFormat, "ASTC_8x8", None),
    "12x12": getattr(UnityPy.enums.TextureFormat, "ASTC_RGB_12x12", None)
    or getattr(UnityPy.enums.TextureFormat, "ASTC_12x12", None),
}


@app.get("/")
def root():
    return {"status": "ok", "service": "unity3d-ios-astc-backend"}


@app.get("/health")
def health():
    return {"status": "ok", "healthy": True}


def _clean_stem(filename: str) -> str:
    base = os.path.basename(filename or "bundle.unity3d")
    for ext in (".unity3d", ".zip", ".UNITY3D", ".ZIP"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base or "bundle"


def _convert_single_bundle(
    src_bundle_path: str,
    dst_bundle_path: str,
    astc_block_size: str,
) -> dict:
    env = UnityPy.load(src_bundle_path)
    converted_textures = 0

    target_fmt = ASTC_FORMAT_MAP.get(astc_block_size)

    for obj in env.objects:
        if obj.type.name == "BuildSettings":
            try:
                data = obj.read()
                if hasattr(data, "platform"):
                    data.platform = 9
                    data.save()
            except Exception:
                pass

        if obj.type.name == "Texture2D":
            try:
                tex = obj.read()
                img = tex.image
                if img is not None and target_fmt is not None:
                    tex.set_image(img, target_format=target_fmt)
                    tex.save()
                    converted_textures += 1
            except Exception:
                pass

    os.makedirs(os.path.dirname(dst_bundle_path), exist_ok=True)
    with open(dst_bundle_path, "wb") as f:
        f.write(env.file.save())

    return {"converted_textures": converted_textures}


@app.post("/convert")
async def convert_endpoint(
    file: UploadFile = File(...),
    target_platform: str = Form("iOS"),
    shadows: str = Form("keep"),
    astc_block_size: str = Form("6x6"),
    shader_remap: str = Form("{}"),
):
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="Missing uploaded file.")

    filename = os.path.basename(file.filename)
    lower_name = filename.lower()
    if not lower_name.endswith((".unity3d", ".zip")):
        raise HTTPException(
            status_code=400,
            detail="Only .unity3d and .zip files are supported.",
        )

    block = (astc_block_size or "6x6").strip()
    if block not in ALLOWED_BLOCKS:
        block = "6x6"

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    out_zip_name = f"{_clean_stem(filename)}_converted.zip"
    zip_buffer = io.BytesIO()

    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = os.path.join(tmpdir, filename)
        with open(in_path, "wb") as f:
            f.write(raw_bytes)

        with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            if lower_name.endswith(".zip"):
                extract_dir = os.path.join(tmpdir, "extracted")
                os.makedirs(extract_dir, exist_ok=True)
                with zipfile.ZipFile(in_path, "r") as zin:
                    zin.extractall(extract_dir)

                found_any = False
                for root_dir, _, files in os.walk(extract_dir):
                    for fname in files:
                        full_in = os.path.join(root_dir, fname)
                        rel_path = os.path.relpath(full_in, extract_dir)
                        if fname.lower().endswith(".unity3d"):
                            found_any = True
                            full_out = os.path.join(tmpdir, "out", rel_path)
                            _convert_single_bundle(full_in, full_out, block)
                            zout.write(full_out, arcname=rel_path)
                        else:
                            zout.write(full_in, arcname=rel_path)

                if not found_any:
                    raise HTTPException(
                        status_code=400,
                        detail="No .unity3d files found inside the uploaded .zip.",
                    )
            else:
                out_bundle = os.path.join(tmpdir, filename)
                _convert_single_bundle(in_path, out_bundle, block)
                zout.write(out_bundle, arcname=filename)

    zip_buffer.seek(0)
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{out_zip_name}"'},
    )
