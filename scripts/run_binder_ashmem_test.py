"""Run the binder-ashmem checkpoint and capture all output to a log."""
import contextlib
import sys
import traceback
from pathlib import Path

log = Path('binder-ashmem-run.log')
diag = Path('binder-ashmem-diag.txt')

def write_diag(text):
    # Append to preserve the test's own diag markers.
    with diag.open('a') as f:
        f.write(text + '\n')

write_diag('wrapper: start')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tests'))
write_diag('wrapper: sys.path set')

with log.open('w') as f:
    try:
        write_diag('wrapper: before runpy')
        import runpy
        write_diag('wrapper: runpy imported')
        # Redirect the test's stdout/stderr into the log file so the
        # ::notice::BINDER_ASHMEM_ACCEPTANCE marker it prints lands in
        # binder-ashmem-run.log, which the workflow greps for acceptance.
        with contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
            runpy.run_path(
                str(Path(__file__).resolve().parent.parent / 'tests' / 'native_binder_ashmem_checkpoint.py'),
                run_name='__main__'
            )
        write_diag('wrapper: runpy returned normally')
    except SystemExit as e:
        write_diag(f'wrapper: SystemExit {e}')
        f.write(f'SystemExit: {e}\n')
        sys.exit(e.code or 1)
    except Exception:
        write_diag('wrapper: Exception')
        traceback.print_exc(file=f)
        sys.exit(1)

content = log.read_text()
if 'BINDER_ASHMEM_ACCEPTANCE' in content:
    print(content)
    sys.exit(0)
else:
    print(content)
    sys.exit(1)
