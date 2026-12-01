"""Run the binder-ashmem checkpoint and capture all output to a log."""
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tests'))

log = Path('binder-ashmem-run.log')
with log.open('w') as f:
    try:
        import runpy
        runpy.run_path(
            str(Path(__file__).resolve().parent.parent / 'tests' / 'native_binder_ashmem_checkpoint.py'),
            run_name='__main__'
        )
    except SystemExit as e:
        f.write(f'SystemExit: {e}\n')
        sys.exit(e.code or 1)
    except Exception:
        traceback.print_exc(file=f)
        sys.exit(1)

# Check if the test passed
content = log.read_text()
if 'BINDER_ASHMEM_ACCEPTANCE' in content:
    print(content)
    sys.exit(0)
else:
    print(content)
    sys.exit(1)
