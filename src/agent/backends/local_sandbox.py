"""Windows 本地文件系统沙箱后端（仅用于本地开发与离线验收）。

生产路径是 OpenSandbox（`src/agent/backends/custom_opensandbox.py`）。在没有
OpenSandbox 集群的机器上，本后端用真实的目录树 + 本地 shell 复刻
`SandboxBackendProtocol` 的文件与命令语义，使多智能体全链路可以在本机跑通：

- 文件操作直接落到 `SANDBOX_LOCAL_ROOT/<sandbox_id>/`，路径对外仍是 POSIX
  绝对路径（`/skills/...`、`/AGENTS.md`），解析时被约束在这个根目录内；
- 命令执行走本机 shell（优先 Git Bash，其次 cmd），执行前把 POSIX 绝对路径
  重写为沙箱根目录下的真实路径；
- 不含容器级隔离、网络隔离和资源配额，因此只在
  `SANDBOX_BACKEND=local` 且 `APP_ENV != production` 时允许启用。

本地模式没有 Linux 侧的 `/opt/skills-venv`，技能脚本直接使用运行本服务的
Python 解释器（由 `SANDBOX_LOCAL_PYTHON` 指定，默认当前解释器）。
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from deepagents.backends.protocol import (
    DeleteResult,
    EditResult,
    ExecuteResponse,
    FileData,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    GrepMatch,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox

MAX_OUTPUT_BYTES = 60_000


class LocalSandboxBackend(BaseSandbox):
    """在本机目录树上实现沙箱语义的开发用后端。"""

    def __init__(self, root: Path, *, sandbox_id: str | None = None,
                 python_executable: str | None = None):
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._id = sandbox_id or f"local-{uuid.uuid4().hex[:12]}"
        self._python = python_executable or os.getenv("SANDBOX_LOCAL_PYTHON") or sys.executable
        self._bin = self._root / ".bin"
        self._bin.mkdir(exist_ok=True)
        self._install_shims()

    # ------------------------------------------------------------------ #
    # 基础属性与路径映射
    # ------------------------------------------------------------------ #
    @property
    def id(self) -> str:
        return self._id

    @property
    def root(self) -> Path:
        return self._root

    def _install_shims(self) -> None:
        """提供 python/python3 入口，避免脚本依赖容器内的 venv 布局。"""
        for name in ("python", "python3"):
            shim = self._bin / name
            if not shim.exists():
                shim.write_text(f'#!/usr/bin/env bash\nexec "{self._python}" "$@"\n',
                                encoding="utf-8", newline="\n")

    def _resolve(self, path: str) -> Path:
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("invalid_path")
        relative = path.lstrip("/")
        target = (self._root / relative).resolve() if relative else self._root
        if target != self._root and self._root not in target.parents:
            raise ValueError("invalid_path")
        return target

    def _posix(self, target: Path) -> str:
        relative = target.resolve().relative_to(self._root).as_posix()
        return "/" if relative in ("", ".") else f"/{relative}"

    # ------------------------------------------------------------------ #
    # 命令执行
    # ------------------------------------------------------------------ #
    def _rewrite_command(self, command: str) -> str:
        """把命令中的 POSIX 绝对路径替换为沙箱根目录下的真实路径。"""
        root = self._root.as_posix()
        special = {"/dev/null": os.devnull, "/dev/stdout": "/dev/stdout",
                   "/dev/stderr": "/dev/stderr"}
        out, index = [], 0
        while index < len(command):
            char = command[index]
            if char != "/" or (index and command[index - 1] not in " \t\n'\"=:(|&"):
                out.append(char)
                index += 1
                continue
            if command.startswith("//", index):
                out.append(char)
                index += 1
                continue
            end = index + 1
            while end < len(command) and command[end] not in " \t\n'\"|&;):,<>":
                end += 1
            token = command[index:end]
            if token in special:
                out.append(special[token])
            elif token.startswith("/") and not token.startswith("/c/") and len(token) > 1:
                out.append(f"{root}{token}")
            else:
                out.append(token)
            index = end
        return "".join(out)

    def _shell_command(self, command: str) -> tuple[list[str], dict]:
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join([str(self._bin), env.get("PATH", "")])
        env["SANDBOX_ROOT"] = str(self._root)
        env["PYTHONIOENCODING"] = "utf-8"
        bash = shutil.which("bash")
        if bash:
            return [bash, "-lc", command], env
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", command], env

    def _run(self, command: str, timeout: int | None) -> ExecuteResponse:
        started = time.monotonic()
        effective = timeout if timeout is not None else 120
        argv, env = self._shell_command(self._rewrite_command(command))
        try:
            completed = __import__("subprocess").run(
                argv, cwd=str(self._root), env=env, capture_output=True,
                timeout=None if effective == 0 else effective,
            )
        except __import__("subprocess").TimeoutExpired:
            return ExecuteResponse(output=f"命令在 {effective} 秒后超时", exit_code=124, truncated=False)
        except FileNotFoundError as exc:
            return ExecuteResponse(output=f"执行命令时出错：{exc}", exit_code=127, truncated=False)

        output = (completed.stdout or b"") + (completed.stderr or b"")
        text = output.decode("utf-8", errors="replace")
        truncated = len(text.encode("utf-8")) > MAX_OUTPUT_BYTES
        if truncated:
            text = text.encode("utf-8")[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore")
        if os.getenv("SANDBOX_LOCAL_TRACE") == "1":
            print(f"[local-sandbox] {command!r} -> exit {completed.returncode} "
                  f"in {time.monotonic() - started:.2f}s", flush=True)
        return ExecuteResponse(output=text, exit_code=completed.returncode, truncated=truncated)

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return self._run(command, timeout)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return await asyncio.to_thread(self._run, command, timeout)

    # ------------------------------------------------------------------ #
    # 文件读写
    # ------------------------------------------------------------------ #
    def _upload(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses = []
        for path, content in files:
            try:
                target = self._resolve(path)
            except ValueError:
                responses.append(FileUploadResponse(path=path, error="invalid_path"))
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                data = content.encode("utf-8") if isinstance(content, str) else content
                target.write_bytes(data)
                responses.append(FileUploadResponse(path=path, error=None))
            except OSError as exc:
                responses.append(FileUploadResponse(path=path, error=f"upload_failed: {exc}"))
        return responses

    def _download(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses = []
        for path in paths:
            try:
                target = self._resolve(path)
            except ValueError:
                responses.append(FileDownloadResponse(path=path, content=None, error="invalid_path"))
                continue
            if not target.is_file():
                responses.append(FileDownloadResponse(path=path, content=None, error="file_not_found"))
                continue
            try:
                responses.append(FileDownloadResponse(path=path, content=target.read_bytes(), error=None))
            except OSError:
                responses.append(FileDownloadResponse(path=path, content=None, error="permission_denied"))
        return responses

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return self._upload(files)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return await asyncio.to_thread(self._upload, files)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self._download(paths)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return await asyncio.to_thread(self._download, paths)

    def write(self, file_path: str, content: str) -> WriteResult:
        response = self._upload([(file_path, content.encode("utf-8"))])[0]
        return WriteResult(error=response.error, path=None if response.error else file_path)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return await asyncio.to_thread(self.write, file_path, content)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        try:
            target = self._resolve(file_path)
        except ValueError:
            return ReadResult(error=f"File '{file_path}': invalid_path")
        if not target.is_file():
            return ReadResult(error=f"File '{file_path}': file_not_found")
        try:
            raw = target.read_bytes()
        except OSError:
            return ReadResult(error=f"File '{file_path}': permission_denied")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            import base64
            return ReadResult(file_data=FileData(content=base64.b64encode(raw).decode("ascii"),
                                                 encoding="base64"))
        lines = text.splitlines(keepends=False)
        start = max(0, int(offset))
        page = lines[start:start + max(0, int(limit))] if limit and limit > 0 else []
        end = start + len(page)
        return ReadResult(
            file_data=FileData(content="\n".join(page), encoding="utf-8"),
            total_lines=len(lines),
            start_line=start + 1 if page else None,
            end_line=end if page else None,
            next_offset=end if end < len(lines) else None,
            no_lines_requested=bool(limit is not None and limit <= 0),
        )

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return await asyncio.to_thread(self.read, file_path, offset, limit)

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        if not old_string:
            return EditResult(error="old_string must not be empty")
        try:
            target = self._resolve(file_path)
        except ValueError:
            return EditResult(error=f"Error: invalid path '{file_path}'")
        if not target.is_file():
            return EditResult(error=f"Error: File '{file_path}' not found")
        text = target.read_text(encoding="utf-8", errors="surrogateescape")
        occurrences = text.count(old_string)
        if occurrences == 0:
            return EditResult(error=f"Error: String not found in file: '{old_string}'")
        if occurrences > 1 and not replace_all:
            return EditResult(error=(f"Error: String '{old_string}' appears multiple times. "
                                     "Use replace_all=True to replace all occurrences."))
        target.write_text(text.replace(old_string, new_string), encoding="utf-8",
                          errors="surrogateescape")
        return EditResult(path=file_path, occurrences=occurrences)

    async def aedit(self, file_path: str, old_string: str, new_string: str,
                    replace_all: bool = False) -> EditResult:
        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

    # ------------------------------------------------------------------ #
    # 目录与检索
    # ------------------------------------------------------------------ #
    def ls(self, path: str) -> LsResult:
        try:
            target = self._resolve(path)
        except ValueError:
            return LsResult(error=f"Path '{path}': invalid_path")
        if not target.exists():
            return LsResult(error=f"Path '{path}': path_not_found")
        if not target.is_dir():
            return LsResult(error=f"Path '{path}': not_a_directory")
        entries = [{"path": self._posix(child), "is_dir": child.is_dir()}
                   for child in sorted(target.iterdir())]
        return LsResult(entries=entries)

    async def als(self, path: str) -> LsResult:
        return await asyncio.to_thread(self.ls, path)

    def delete(self, file_path: str) -> DeleteResult:
        try:
            target = self._resolve(file_path)
        except ValueError:
            return DeleteResult(error=f"Error: invalid path '{file_path}'")
        if not target.exists() and not target.is_symlink():
            return DeleteResult(error=f"Error: '{file_path}' not found")
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError as exc:
            return DeleteResult(error=f"Error deleting file '{file_path}': {exc}")
        return DeleteResult(path=file_path)

    async def adelete(self, file_path: str) -> DeleteResult:
        return await asyncio.to_thread(self.delete, file_path)

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None,
             *, max_count: int | None = None) -> GrepResult:
        try:
            root = self._resolve(path or "/")
        except ValueError:
            return GrepResult(error=f"Path '{path}': invalid_path")
        if not root.exists():
            return GrepResult(error=f"Path '{path}': path_not_found")
        matches: list[GrepMatch] = []
        candidates = [root] if root.is_file() else sorted(root.rglob("*"))
        for candidate in candidates:
            if not candidate.is_file():
                continue
            if glob and not fnmatch.fnmatch(candidate.name, glob) and \
                    not fnmatch.fnmatch(candidate.relative_to(root).as_posix(), glob):
                continue
            try:
                text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if pattern in line:
                    matches.append({"path": self._posix(candidate), "line": number, "text": line})
                    if max_count is not None and len(matches) > max_count:
                        return GrepResult(matches=matches[:max_count], truncated=True)
        return GrepResult(matches=matches)

    async def agrep(self, pattern: str, path: str | None = None, glob: str | None = None,
                    *, max_count: int | None = None) -> GrepResult:
        return await asyncio.to_thread(
            lambda: self.grep(pattern, path, glob, max_count=max_count))

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        try:
            root = self._resolve(path or "/")
        except ValueError:
            return GlobResult(error=f"Path '{path}': invalid_path")
        if not root.exists():
            return GlobResult(error=f"Path '{path}': path_not_found")
        search = pattern or "*"
        found = [item for item in root.rglob("*")] if "**" in search or "/" in search \
            else list(root.iterdir())
        matched = [item for item in found
                   if fnmatch.fnmatch(item.name, search.replace("**/", ""))
                   or fnmatch.fnmatch(item.relative_to(root).as_posix(), search)]
        return GlobResult(matches=[{"path": self._posix(item), "is_dir": item.is_dir()}
                                   for item in sorted(matched)])

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        return await asyncio.to_thread(self.glob, pattern, path)


def local_sandbox_root() -> Path:
    base = Path(os.getenv("SANDBOX_LOCAL_ROOT", ".local/sandboxes"))
    if not base.is_absolute():
        base = Path(__file__).resolve().parents[3] / base
    return base


def create_local_sandbox(sandbox_id: str | None = None) -> LocalSandboxBackend:
    sandbox_id = sandbox_id or f"local-{uuid.uuid4().hex[:12]}"
    return LocalSandboxBackend(local_sandbox_root() / sandbox_id, sandbox_id=sandbox_id)


def destroy_local_sandbox(sandbox_id: str) -> None:
    target = (local_sandbox_root() / sandbox_id).resolve()
    if local_sandbox_root().resolve() not in target.parents:
        return
    shutil.rmtree(target, ignore_errors=True)
