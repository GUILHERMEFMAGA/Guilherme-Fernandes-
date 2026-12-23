"""Send a small image back as job annotations (the sandbox cannot download artifacts)."""
import base64
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
if path.is_file():
    data = base64.b64encode(path.read_bytes()).decode()
    for n, start in enumerate(range(0, min(len(data), 20 * 3600), 3600)):
        level = "notice" if n < 10 else "warning"
        print(f"::{level} title={path.name.replace('.', '_')}-{n:02d}::{data[start:start + 3600]}")
else:
    print(f"::notice title=missing::{path.name}")
