"""Read-only package planning, followed by explicitly requested local deployment."""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import platform
import subprocess

import core
from i18n import tr


@dataclass(frozen=True)
class PlanNotice:
    source: str
    fields: tuple = ()

    def render(self):
        return tr(self.source, **dict(self.fields))


@dataclass
class LocalPlan:
    main: Path
    manifest: core.Manifest
    current: str
    action: str
    dependencies: list[Path] = field(default_factory=list)
    _notes: dict[PlanNotice, None] = field(default_factory=dict)
    _issues: dict[PlanNotice, None] = field(default_factory=dict)
    hashes: dict = field(default_factory=dict)

    @property
    def notes(self):
        return [notice.render() for notice in self._notes]

    @property
    def issues(self):
        return [notice.render() for notice in self._issues]

    def add_note(self, source, **fields):
        self._notes[PlanNotice(source, tuple(fields.items()))] = None

    def add_issue(self, source, **fields):
        self._issues[PlanNotice(source, tuple(fields.items()))] = None

    @property
    def ready(self):
        return self.action in ("安装", "更新", "重新部署") and not self._issues


def inventory():
    script = r"""
$items = @(Get-AppxPackage | ForEach-Object {
    [pscustomobject]@{name=[string]$_.Name;version=[string]$_.Version;
    publisher=[string]$_.Publisher;arch=([string]$_.Architecture).ToLowerInvariant();
    framework=[bool]$_.IsFramework;status=[string]$_.Status}
})
ConvertTo-Json -InputObject $items -Depth 3 -Compress
"""
    try:
        result = subprocess.run(core.ps_command(script), capture_output=True, encoding="utf-8", errors="replace",
                                timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise core.AppError(tr("无法读取当前用户的应用版本：\n") + (result.stderr or result.stdout)[-2000:])
        data = json.loads(result.stdout.lstrip("\ufeff").strip())
        if not isinstance(data, list):
            raise ValueError("expected an array")
        for item in data:
            if not isinstance(item, dict) or not all(k in item for k in ("name", "publisher", "version", "arch", "framework", "status")):
                raise ValueError("invalid package entry")
        return data
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise core.AppError(tr("无法读取已安装应用，请查看日志后重试：") + str(exc)) from exc


def read_local(path):
    path = Path(path).resolve()
    if path.suffix.lower().lstrip(".") not in core.EXTENSIONS or not path.is_file():
        raise core.AppError(tr("请选择 APPX、MSIX、APPXBUNDLE 或 MSIXBUNDLE 文件。"))
    errors = []
    for arch in core.supported_arches():
        try:
            return core.read_manifest(path, arch)
        except core.AppError as exc:
            errors.append(str(exc))
    raise core.AppError(errors[0])


def matches(dep, item, target_arch):
    arch = dep.get("arch", "neutral")
    if arch == "neutral":
        arch = target_arch
    return (item["name"].lower() == dep["name"].lower()
            and (not dep.get("publisher") or item["publisher"] == dep["publisher"])
            and item["arch"] in (arch, "neutral")
            and core.version_tuple(item["version"]) >= core.version_tuple(dep["version"]))


def manifest_record(manifest):
    return {"name": manifest.name, "publisher": manifest.publisher,
            "arch": manifest.arch, "version": manifest.version}


def installed_dependency(dep, installed, target_arch):
    return any(p["framework"] and p["status"] == "Ok" and matches(dep, p, target_arch) for p in installed)


def file_hash(path, cancel=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if cancel is not None:
                core.check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def analyze(main, extra=(), *, installed=None, cancel=None, emit=lambda *args: None):
    main = Path(main).resolve()
    manifest = read_local(main)
    if manifest.resource:
        raise core.AppError(tr("所选文件是资源包，请选择应用主包或捆绑包。"))
    installed = inventory() if installed is None else installed
    existing = [p for p in installed if p["name"].lower() == manifest.name.lower() and p["publisher"] == manifest.publisher]
    best = max(existing, key=lambda p: core.version_tuple(p["version"]), default=None)
    action = "安装"
    if best:
        comparison = (core.version_tuple(manifest.version) > core.version_tuple(best["version"])) - (core.version_tuple(manifest.version) < core.version_tuple(best["version"]))
        action = "更新" if comparison > 0 else ("本机版本更高" if comparison < 0 else ("已是同版" if best["status"] == "Ok" else "重新部署"))
    plan = LocalPlan(main, manifest, best["version"] if best else "未安装", action)
    emit("log", f"{manifest.name}: {tr(plan.current)} → {manifest.version} ({tr(action)})")
    if any(p["name"].lower() == manifest.name.lower() and p["publisher"] != manifest.publisher for p in installed) and not best:
        plan.add_issue("存在同名但发布者不同的应用，请核对所选安装包。")
    if action in ("已是同版", "本机版本更高"):
        plan.add_note("已安装相同或更高版本；不会重复安装或降级。")
        return plan

    def check_os(meta):
        version = platform.win32_ver()[1]
        if version and meta.minimums and core.version_tuple(version) < min(map(core.version_tuple, meta.minimums)):
            plan.add_issue("{name} 要求 Windows ≥ {minimum}。", name=meta.name, minimum=min(meta.minimums, key=core.version_tuple))

    check_os(manifest)
    paths = {main}
    inputs = [main.parent, *(Path(p).resolve() for p in extra)]
    for item in inputs:
        if not item.exists():
            plan.add_issue("依赖位置不存在：{path}", path=item)
            continue
        candidates = item.iterdir() if item.is_dir() else [item]
        for path in candidates:
            if path.is_file() and path.suffix.lower().lstrip(".") in core.EXTENSIONS:
                paths.add(path.resolve())
                if len(paths) > 500:
                    raise core.AppError(tr("目录内超过 500 个安装包，请将本次主包和依赖放入单独目录。"))
    available = []
    for path in sorted(paths, key=str):
        if cancel is not None:
            core.check_cancel(cancel)
        if path == main:
            continue
        try:
            meta = read_local(path)
            if meta.framework and not meta.resource:
                available.append((path, meta))
        except core.AppError as exc:
            emit("log", tr("忽略不适配或无法读取的候选文件 {filename}：{error}", filename=path.name, error=exc))
    visiting, visited = set(), set()

    def visit(path, meta):
        if path in visiting:
            raise core.AppError(tr("检测到循环依赖：") + meta.name)
        if path in visited:
            return
        visiting.add(path)
        for dep in meta.dependencies:
            target_arch = meta.arch if meta.arch != "neutral" else core.system_arch()
            if installed_dependency(dep, installed, target_arch):
                plan.add_note("已满足依赖：{name} ≥ {version}", name=dep["name"], version=dep["version"])
                continue
            choices = [(p, m) for p, m in available if matches(dep, manifest_record(m), target_arch)]
            if not choices:
                arch = dep.get("arch", "neutral")
                plan.add_issue("缺少依赖：{name} ≥ {version}（{arch}）。请添加对应依赖文件或目录后重新检查。", name=dep["name"], version=dep["version"], arch=arch)
                continue
            child, child_meta = max(choices, key=lambda pair: (core.version_tuple(pair[1].version), pair[1].arch == target_arch))
            check_os(child_meta)
            visit(child, child_meta)
        visiting.remove(path)
        visited.add(path)
        if path != main:
            plan.dependencies.append(path)
        emit("log", tr("正在校验文件：") + path.name)
        plan.hashes[path] = file_hash(path, cancel)
        if read_local(path) != meta:
            raise core.AppError(tr("检查过程中安装包发生变化，请重新检查：") + str(path))

    visit(main, manifest)
    return plan


def describe(plan):
    m = plan.manifest
    lines = [tr("应用：") + m.name, tr("发布者：") + m.publisher, tr("类型：") + (tr("运行库") if m.framework else tr("应用")),
             tr("架构：") + m.arch, tr("当前版本：") + tr(plan.current), tr("安装包版本：") + m.version,
             tr("操作：") + tr(plan.action), tr("主包：") + str(plan.main), ""]
    lines.extend(tr("将安装依赖：") + p.name for p in plan.dependencies)
    lines.extend(plan.notes)
    lines.extend(plan.issues)
    if plan.ready:
        lines.append(tr("\n检查完成。点击下方按钮开始；Windows 将校验签名并安装到当前用户。"))
    return "\n".join(lines)


def execute(plan, emit, force_shutdown=False):
    if not plan.ready:
        raise core.AppError(tr("当前计划不能安装，请先解决检查结果中的问题或选择更新版本。"))
    emit("log", describe(plan))
    return core.install_packages(plan.main, plan.dependencies, plan.manifest, plan.hashes, emit, force_shutdown=force_shutdown)
