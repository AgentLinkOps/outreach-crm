"""Build the portable Python CLI from the public runtime files."""
from pathlib import Path
import shutil
import sys
import tempfile
import zipapp

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    stage = Path(tmp)
    package = stage / "sequencer"
    package.mkdir()
    for pattern in ("*.py", "*.sql"):
        for source in (root / "sequencer").glob(pattern):
            shutil.copyfile(source, package / source.name)
    shutil.copyfile(root / "LICENSE", stage / "LICENSE")

    shutil.copyfile(root / "demo.py", stage / "demo.py")
    (stage / "__main__.py").write_text(
        "import sys\n"
        "if sys.version_info < (3, 10):\n"
        "    sys.exit('Outreach CRM requires Python 3.10 or newer.')\n"
        "from sequencer.__main__ import main\n"
        "sys.exit(main())\n"
    )
    zipapp.create_archive(stage, sys.argv[1], interpreter="/usr/bin/env python3")
