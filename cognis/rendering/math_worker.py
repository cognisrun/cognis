"""Isolated KaTeX renderer. No application imports, callbacks or shared macros."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).with_name("katex")
DIGEST = "2e73e3a8dc215d4e40a68d6bdbc5b38b86f82a2140b20041b0b925f1040398bc"


def assets(root: Path = ROOT) -> tuple[str, str]:
    """Verify all bytes before evaluating the engine or embedding font data."""
    names = ["katex.min.js", "katex.min.css", "LICENSE"]
    names.extend(sorted(p.relative_to(root).as_posix() for p in root.glob("fonts/*.ttf")))
    files = {name: (root / name).read_bytes() for name in names}
    checks = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    )
    if hashlib.sha256(checks.encode()).hexdigest() != DIGEST:
        raise ValueError("KaTeX asset integrity failure")

    def font(match: re.Match[str]) -> str:
        data = base64.b64encode(files[match[1]]).decode()
        return f'src:url(data:font/ttf;base64,{data}) format("truetype")'

    css, count = re.subn(
        r"""src:[^;}]*?url\(["']?(fonts/[^)"']+\.ttf)["']?\)[^;}]*""",
        font,
        files["katex.min.css"].decode(),
    )
    if count != 20 or "fonts/" in css:
        raise ValueError("Incomplete KaTeX font set")
    return files["katex.min.js"].decode(), css


def main() -> None:
    """Read one bounded batch; report invalid expressions by position only."""
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
    engine, _ = assets()
    batch = json.loads(sys.stdin.buffer.read(128 << 10))
    if not isinstance(batch, list) or len(batch) > 32:
        raise ValueError("Invalid batch")
    js = importlib.import_module("quickjs")
    context = js.Context()
    context.set_memory_limit(48 << 20)
    context.set_max_stack_size(1 << 20)
    context.set_time_limit(2)
    context.eval(engine)
    render = context.eval(
        """(tex,displayMode)=>katex.renderToString(tex,{
        displayMode,output:"htmlAndMathml",trust:false,strict:"error",
        throwOnError:true,maxSize:10,maxExpand:100,macros:{}})"""
    )
    results: list[str | None] = []
    for tex, display in batch:
        if not isinstance(tex, str) or not 0 < len(tex) <= 512 or type(display) is not bool:
            raise ValueError("Invalid input")
        try:
            value = render(tex, display)
        except js.JSException:
            results.append(None)
            continue
        results.append(value if len(value.encode()) <= 65536 and "<math" in value else None)
    json.dump(results, sys.stdout)


if __name__ == "__main__":
    main()
