"""Certificate SVG templating, rasterization (via rsvg-convert) and R2 upload.

Moved in-process from the former ``send-certificates`` service so the Backend
generates and uploads certificates directly without a second HTTP server.
"""

import logging
import os
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from app.clients import get_r2_client
from app.config import config
from app.DB.schema import MembersGender
from app.routers.email_models import CertificateFormat, CertificateGenerationRequest, CertificateLanguage

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
FONTCONFIG_FILE = ASSETS_DIR / "fonts.conf"
EMAIL_TEMPLATE_PATH = ASSETS_DIR / "email_template.html"

SVG_NS = "http://www.w3.org/2000/svg"
CENTER_X = 800
EVENT_NAME_CHAR_THRESHOLD = 80

CONTENT_TYPES = {"png": "image/png", "pdf": "application/pdf"}

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")


def _render_env() -> dict[str, str]:
    return {**os.environ, "FONTCONFIG_FILE": str(FONTCONFIG_FILE)}


def svg_to_raster(
    svg_path: str, output_path: str | None = None, width: int = 1440, height: int = 1024, fmt: str = "png"
) -> str:
    if output_path is None:
        output_path = svg_path.replace(".svg", f".{fmt}")

    rsvg = shutil.which("rsvg-convert")
    if not rsvg:
        raise RuntimeError("rsvg-convert not found (install librsvg2-bin)")

    subprocess.run(
        [rsvg, "-w", str(width), "-h", str(height), "-f", fmt, "-o", output_path, svg_path],
        check=True,
        cwd=str(ROOT_DIR),
        env=_render_env(),
    )
    logger.info("%s saved: %s", fmt.upper(), output_path)
    return output_path


def replace_placeholder(
    root: ET.Element, element_id: str, value: str, lang: CertificateLanguage, center_x: int = CENTER_X
) -> bool:
    el = root.find(f'.//{{{SVG_NS}}}text[@id="{element_id}"]')
    if el is None:
        return False
    tspan = el.find(f"{{{SVG_NS}}}tspan")
    y = tspan.get("y") if tspan is not None else el.get("y")
    if tspan is not None:
        el.remove(tspan)
    if not center_x:
        el.set("x", str(float(root.get("width", "1440")) / 2))
    el.set("x", str(center_x))
    if y:
        el.set("y", y)
    el.set("text-anchor", "middle")
    if lang == CertificateLanguage.ARABIC:
        el.set("direction", "rtl")
    if element_id == "{{event_name}}" and len(value) > EVENT_NAME_CHAR_THRESHOLD:
        original_size = float(el.get("font-size", "32"))
        el.set("font-size", str(original_size * EVENT_NAME_CHAR_THRESHOLD / len(value)))
    el.text = value
    return True


def generate_certificate(
    svg_certificate_file_path: str,
    name: str,
    event_name: str,
    date: str,
    gender: MembersGender,
    lang: CertificateLanguage,
    output_dir: str = "/tmp",
    fmt: str = "png",
) -> str:
    if lang == CertificateLanguage.ENGLISH:
        event_name_text = f'Has attended "{event_name}"'
        date_text = f"On {date} We wish them continued success in their career journey."
        student_gendered = "The Student"
    elif lang == CertificateLanguage.ARABIC:
        event_name_text = f'قد حضر{"ت" if gender == MembersGender.FEMALE else ""} "{event_name}"'
        date_text = f"بتاريخ {date} نتمنى دوام التوفيق والنجاح في مسيرتهم المهنية."
        student_gendered = "الطالب" if gender == MembersGender.MALE else "الطالبة"
    else:
        raise ValueError("Unsupported language")

    replacements = {
        "{{name}}": name,
        "{{event_name}}": event_name_text,
        "{{date}}": date_text,
        "{{gender}}": student_gendered,
    }

    tree = ET.parse(svg_certificate_file_path)
    root = tree.getroot()
    for placeholder, value in replacements.items():
        replace_placeholder(root, placeholder, value, lang)

    os.makedirs(output_dir, exist_ok=True)
    # Keep filenames safe even if a member name contains a path separator.
    safe_name = name.replace("/", "_").replace("\\", "_")
    output_svg = os.path.join(output_dir, f"{safe_name}-{os.path.basename(svg_certificate_file_path)}")
    with open(output_svg, "w", encoding="utf-8") as f:
        f.write(ET.tostring(root, encoding="unicode"))

    output = svg_to_raster(output_svg, fmt=fmt)
    os.remove(output_svg)
    logger.info("Certificate generated: %s", output)
    return output


def resolve_template(lang: CertificateLanguage, official: bool) -> Path:
    kind = "official" if official else "unofficial"
    return ASSETS_DIR / f"{kind}-{lang.value}.svg"


def render_certificate_bytes(cert_request: CertificateGenerationRequest) -> tuple[bytes, str]:
    """Generate a certificate file and return ``(bytes, content_type)``."""
    template = resolve_template(cert_request.language, cert_request.event.official)
    if not template.exists():
        raise FileNotFoundError(f"Template not found: {template}")

    fmt = cert_request.format.value
    with tempfile.TemporaryDirectory() as tmp_dir:
        output_path = generate_certificate(
            svg_certificate_file_path=str(template),
            name=cert_request.member.name,
            event_name=cert_request.event.name,
            date=cert_request.event.date,
            gender=cert_request.member.gender,
            lang=cert_request.language,
            output_dir=tmp_dir,
            fmt=fmt,
        )
        with open(output_path, "rb") as f:
            content = f.read()

    content_type = CONTENT_TYPES.get(
        fmt, "image/png" if cert_request.format == CertificateFormat.PNG else "application/pdf"
    )
    return content, content_type


def upload_certificate(file_path: str, fmt: str) -> str:
    """Upload a generated certificate to Cloudflare R2 and return its public URL."""
    key = f"certificate-downloads/{uuid.uuid4()}.{fmt}"
    content_type = CONTENT_TYPES.get(fmt, "application/octet-stream")

    client = get_r2_client()
    client.upload_file(file_path, config.R2_BUCKET_NAME, key, ExtraArgs={"ContentType": content_type})

    url = f"{config.R2_PUBLIC_URL.rstrip('/')}/{key}"
    logger.info("Uploaded certificate to R2: %s", url)
    return url
