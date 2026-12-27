"""Patch Game recovery uses authenticated HTTPS and verifies release pins."""

import hashlib
import json
import os
import ssl
import subprocess
import urllib.error
from pathlib import Path
from unittest.mock import Mock

import pytest

import Utils

from .. import RuntimeDownload
from ..client_support import goa_download
from ..installer_support import installation, resources
from ..kh02 import host_runtime
from ..platform_support import patch_download, xinput_runtime
from .runtime_download_fixture import loader_notice_zip, probe_release_payload

URL = "https://github.com/ashandarei/ue4ss-goa/releases/download/v3.0.5/UE4SS.dll"
DATA = b"test DLL"
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture(autouse=True)
def isolated_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(Utils.user_path, "cached_path", str(tmp_path), raising=False)
    for key in ("SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(patch_download.shutil, "which", lambda name: "/usr/bin/curl")
    monkeypatch.setattr(patch_download.subprocess, "run", Mock(side_effect=AssertionError("unexpected process")))


def expired():
    return urllib.error.URLError(ssl.SSLCertVerificationError("certificate has expired"))


def test_windows_or_host_curl_retry_is_bounded_and_uses_verified_https():
    paths = []

    def download(command, **kwargs):
        assert command[1] == "--disable"  # Ignore user curl config.
        if os.name == "nt":
            assert Path(command[0]) == Path(os.environ["SystemRoot"]) / "System32/curl.exe"
        assert command[-2:] == ["--", URL]
        for option in ("--proto", "--proto-redir"):
            assert command[command.index(option) + 1] == "=https"
        assert "--insecure" not in command and "-k" not in command
        assert command[command.index("--max-filesize") + 1] == str(len(DATA))
        assert kwargs["timeout"] == 65
        assert "LD_LIBRARY_PATH" not in kwargs["env"] and "LD_PRELOAD" not in kwargs["env"]
        output = Path(command[command.index("--output") + 1])
        paths.append(output)
        output.write_bytes(DATA)
        return subprocess.CompletedProcess(command, 0)

    subprocess.run.side_effect = download
    fetch = Mock(side_effect=expired())
    assert patch_download.read_patch_asset(URL, len(DATA), fetch) == DATA
    fetch.assert_called_once_with(URL, len(DATA))
    subprocess.run.assert_called_once()
    assert not paths[0].exists()


@pytest.mark.parametrize("failure", [
    FileNotFoundError("no curl"), subprocess.TimeoutExpired("curl", 65),
    subprocess.CompletedProcess("curl", 60, stderr=b"certificate has expired"),
])
def test_failed_retry_identifies_asset_and_certificate_failure(failure):
    if isinstance(failure, BaseException):
        subprocess.run.side_effect = failure
    else:
        subprocess.run.side_effect = None
        subprocess.run.return_value = failure
    with pytest.raises(OSError) as error:
        patch_download.read_patch_asset(URL, len(DATA), Mock(side_effect=expired()))
    assert "Certificate verification failed for UE4SS.dll" in str(error.value)
    subprocess.run.assert_called_once()


@pytest.mark.parametrize("override", ["SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE"])
def test_explicit_ca_policy_is_never_bypassed(override, monkeypatch):
    monkeypatch.setenv(override, "custom")
    with pytest.raises(OSError, match="expired"):
        patch_download.read_patch_asset(URL, len(DATA), Mock(side_effect=expired()))
    subprocess.run.assert_not_called()


@pytest.mark.parametrize("error", [TimeoutError(), urllib.error.HTTPError(URL, 403, "denied", {}, None)])
def test_unrelated_errors_do_not_trigger_a_second_request(error):
    with pytest.raises(OSError):
        patch_download.read_patch_asset(URL, len(DATA), Mock(side_effect=error))
    subprocess.run.assert_not_called()


@pytest.mark.parametrize("corrupt", [False, True])
def test_first_patch_with_empty_cache_and_release_pins(tmp_path, monkeypatch, corrupt):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    game = tmp_path / "game"
    win64 = game / "Binaries/Win64"
    win64.mkdir(parents=True)
    (win64 / "UE4SS.dll").write_bytes(b"original")
    probe, payload = probe_release_payload()
    notices = loader_notice_zip()
    files = {"UE4SS.dll": DATA, "dwmapi.dll": b"proxy", "KH3AP-Licenses-v3.0.5.zip": notices,
             probe["asset"]: payload, goa_download.KH3_GOA_MOD_FILE_NAME: b"GoA", host_runtime.HOST_PAK: b"map"}

    def digest(name):
        return hashlib.sha256(files[name]).hexdigest()

    config = {
        "repository": RuntimeDownload.REPOSITORY, "release_tag": "v3.0.5",
        "ue4ss_sha256": DIGEST, "proxy_sha256": {"dwmapi.dll": digest("dwmapi.dll")},
        "dll_sizes": {name: len(files[name]) for name in RuntimeDownload.DLL_NAMES},
        "notices_size": len(notices), "notices_sha256": hashlib.sha256(notices).hexdigest(),
    }
    (bundle / RuntimeDownload.RELEASE_CONFIG_NAME).write_text(json.dumps(config))
    (bundle / "UE4SS-settings.ini").write_text("[General]\n")
    pin = tmp_path / "probe.json"
    pin.write_text(json.dumps(probe))
    monkeypatch.setattr(resources, "RUNTIME_WIN64_DIR", bundle)
    monkeypatch.setattr(resources, "_runtime_resource", lambda *parts: pin)
    prerequisite = Mock(return_value={"ready": True})
    monkeypatch.setattr(installation, "prepare_xinput_runtime", prerequisite)
    monkeypatch.setattr(goa_download, "KH3_GOA_MOD_SIZE", len(b"GoA"))
    monkeypatch.setattr(goa_download, "KH3_GOA_MOD_SHA256", digest(goa_download.KH3_GOA_MOD_FILE_NAME).upper())
    monkeypatch.setattr(host_runtime, "host_manifest", lambda resource: {
        "repository": "ashandarei/AP-GOA-KH3", "release_tag": "2.0.4", "file": host_runtime.HOST_PAK,
        "size": len(b"map"), "sha256": digest(host_runtime.HOST_PAK),
    })
    if corrupt:
        files[probe["asset"]] = b"x" * len(payload)
    fetch = Mock(side_effect=expired())
    monkeypatch.setattr("urllib.request.urlopen", fetch)
    curl = Mock(side_effect=lambda url, size: files[url.rsplit("/", 1)[1]])
    monkeypatch.setattr(patch_download, "_curl_download", curl)
    result = installation.install_kh3_runtime(game)
    if corrupt:
        assert result["status"] == "error"
        assert (win64 / "UE4SS.dll").read_bytes() == b"original"
        assert not (win64 / "dwmapi.dll").exists()
        prerequisite.assert_not_called()
        return
    assert result["status"] == "ok", result["errors"]
    assert (win64 / "UE4SS.dll").read_bytes() == DATA
    assert (win64 / "dwmapi.dll").read_bytes() == b"proxy"
    assert (win64 / "Mods/KH3APProbeCpp/dlls/main.dll").read_bytes() == b"probe"
    assert goa_download.download_goa_mod(tmp_path / "mods")
    assert host_runtime.host_pak_bytes() == b"map"
    assert fetch.call_count == curl.call_count == len(files)
    assert {call.args[0].rsplit("/", 1)[1] for call in curl.call_args_list} == set(files)


def test_directx_retry_still_requires_microsoft_signature(monkeypatch):
    monkeypatch.setattr(xinput_runtime, "DIRECTX_SIZE", len(DATA))
    monkeypatch.setattr(xinput_runtime, "DIRECTX_SHA256", DIGEST)
    monkeypatch.setattr(xinput_runtime, "_read_url", Mock(side_effect=expired()))
    curl = Mock(return_value=DATA)
    monkeypatch.setattr(patch_download, "_curl_download", curl)
    signature = Mock(side_effect=RuntimeError("bad signature"))
    monkeypatch.setattr(xinput_runtime, "_verify_microsoft_signature", signature)
    with pytest.raises(RuntimeError, match="bad signature"):
        xinput_runtime._directx_package()
    curl.assert_called_once_with(xinput_runtime.DIRECTX_URL, len(DATA))
    signature.assert_called_once()
    assert not xinput_runtime.directx_cache_path().exists()
