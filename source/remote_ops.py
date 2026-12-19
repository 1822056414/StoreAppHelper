"""Microsoft package direct links, used when browser resolution is needed."""
import json
from pathlib import Path
import time
import urllib.parse
import uuid
import zipfile

import core
import download_state
import local_ops
from i18n import tr


def direct_downloads(text, target, cancel, emit, *, max_connections=core.DEFAULT_CONNECTIONS):
    urls = list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
    if not urls or len(urls) > 40:
        raise core.AppError(tr("请每行粘贴一个下载链接，最多 40 个。"))
    # Validate every destination before downloading anything.
    if any(urllib.parse.urlsplit(url).scheme == "http" for url in urls):
        raise core.AppError(tr("HTTP 分发直链需要配套校验值，请使用在线解析或导入结果 HTML 自动读取；此入口接受 HTTPS 直链。"))
    urls = [core.download_url(url) for url in urls]
    folder = Path(target) / (time.strftime("%Y%m%d-%H%M%S") + "-direct-" + uuid.uuid4().hex[:6])
    folder.mkdir(parents=True, exist_ok=False)
    emit("folder", str(folder))
    records, packages = [], []
    for i, url in enumerate(urls, 1):
        core.check_cancel(cancel)
        provisional = f"Downloaded.Package{i}_0.0.0.0_neutral__download.msix"
        package = core.Package(provisional, url, f"Downloaded.Package{i}", "0.0.0.0", "neutral", "", "download", "msix")
        emit("log", tr("正在下载第 {index}/{count} 个直链安装包", index=i, count=len(urls)))
        options = {"max_connections": max_connections} if max_connections != core.DEFAULT_CONNECTIONS else {}
        path, digest = core.download(package, folder, cancel, emit,
                                     cache_root=Path(target) / download_state.CACHE_NAME, **options)
        manifest = local_ops.read_local(path)
        with zipfile.ZipFile(path) as archive:
            ext = "msixbundle" if "AppxMetadata/AppxBundleManifest.xml" in archive.namelist() else "msix"
        actual = folder / f"{manifest.name}_{manifest.version}_{manifest.arch}_{uuid.uuid4().hex[:6]}.{ext}"
        path.rename(actual)
        records.append({"file": actual.name, "name": manifest.name, "version": manifest.version,
                        "publisher": manifest.publisher, "sha256": digest,
                        "source_host": urllib.parse.urlsplit(url).hostname})
        packages.append((actual, manifest))
    (folder / "download-report.json").write_text(json.dumps({"packages": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    apps = [(p, m) for p, m in packages if not m.framework and not m.resource]
    if not apps and len(packages) == 1 and not packages[0][1].resource:
        apps = packages
    if not apps or len({(m.name, m.publisher) for _, m in apps}) != 1:
        raise core.AppError(tr("下载已保存，但无法确定唯一主包。请在“安装 / 更新本地包”中选择所需应用，文件目录：\n") + str(folder))
    return max(apps, key=lambda pair: core.version_tuple(pair[1].version))[0]
