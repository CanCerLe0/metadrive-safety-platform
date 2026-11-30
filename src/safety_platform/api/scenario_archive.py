"""Portable native export and a JSON-only reader for untrusted ZIP uploads."""

import hashlib
import io
import json
import re
import stat
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as ZipCompressionError

from safety_platform.domain.registry import ScenarioRegistry, validate_spec
from safety_platform.sim.bundle import INDEX_FILES, MANIFEST_FILE, SPEC_FILE, BundleManifest, BundleSnapshot

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_EXPANDED_BYTES = 32 * 1024 * 1024
MAX_JSON_BYTES = 128 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")


def _safe_scene_filename(name: str) -> bool:
    return (
        name.startswith("sd_") and name.endswith(".pkl")
        and len(name.encode("utf-8")) <= 255
        and not any(character in name for character in "/\\")
        and not any(ord(character) < 32 or ord(character) == 127 for character in name)
    )


class InvalidArchive(ValueError):
    pass


def export_zip(snapshot: BundleSnapshot) -> bytes:
    result = io.BytesIO()
    with ZipFile(result, mode="w", compression=ZIP_DEFLATED) as archive:
        for name in (MANIFEST_FILE, *sorted(snapshot.manifest.files)):
            archive.write(snapshot.directory / name, name)
        archive.comment = (
            f"MetaDrive {snapshot.manifest.metadrive_version}\n"
            f"Source commit {snapshot.manifest.metadrive_sha}\n"
            "Extract into a dedicated directory, then run:\n"
            "safety-platform run-bundle <extracted-directory>\n"
            "Only run native bundles from a trusted source.\n"
        ).encode("utf-8")
    return result.getvalue()


def _read_json(archive: ZipFile, name: str) -> tuple[dict, bytes]:
    entry = archive.getinfo(name)
    if entry.file_size > MAX_JSON_BYTES:
        raise InvalidArchive("archive JSON exceeds the size limit")
    with archive.open(entry) as member:
        data = member.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise InvalidArchive("archive JSON exceeds the size limit")
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict):
        raise InvalidArchive("archive JSON must be an object")
    return value, data


def import_spec(data: bytes | bytearray, registry: ScenarioRegistry):
    """Validate the layout and spec. Never extract or open a native ZIP member."""
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if len(entries) != 5 or len(names) != len(entries):
                raise InvalidArchive("archive contains missing, unexpected or duplicate members")
            if sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
                raise InvalidArchive("archive exceeds the expanded size limit")
            for entry in entries:
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if (entry.is_dir() or entry.filename != entry.orig_filename
                        or mode not in (0, stat.S_IFREG) or entry.flag_bits & 1):
                    raise InvalidArchive("archive contains an unsafe member")
            manifest_data, _ = _read_json(archive, MANIFEST_FILE)
            manifest = BundleManifest(**manifest_data)
            if (not isinstance(manifest.scene_file, str) or not _safe_scene_filename(manifest.scene_file)
                    or manifest.reactive_traffic is not False
                    or not isinstance(manifest.files, dict)):
                raise InvalidArchive("invalid archive manifest")
            expected = {manifest.scene_file, *INDEX_FILES, SPEC_FILE}
            if (set(manifest.files) != expected or names != expected | {MANIFEST_FILE}
                    or any(not isinstance(digest, str) or not DIGEST.fullmatch(digest)
                           for digest in manifest.files.values())):
                raise InvalidArchive("archive members do not match the manifest")
            raw_spec, spec_bytes = _read_json(archive, SPEC_FILE)
            if hashlib.sha256(spec_bytes).hexdigest() != manifest.files[SPEC_FILE]:
                raise InvalidArchive("spec digest does not match the manifest")
    except InvalidArchive:
        raise
    except (BadZipFile, ZipCompressionError, KeyError, ValueError, TypeError, UnicodeError, OSError, RuntimeError,
            RecursionError) as exc:
        raise InvalidArchive("invalid scenario ZIP or JSON") from exc

    spec = validate_spec(raw_spec, registry=registry)
    if (spec.fingerprint(), spec.template_id, spec.template_version, spec.seed) != (
        manifest.scene_id, manifest.template_id, manifest.template_version, manifest.seed,
    ):
        raise InvalidArchive("manifest does not match the scenario spec")
    return spec
