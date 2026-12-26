import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    "import sys, time; "
    "sys.path.insert(0, r'{root}'); "
    "from kxko_runtime.instance_lock import acquire_agent_instance; "
    "print('READY' if acquire_agent_instance('{name}') else 'BUSY', flush=True); "
    "time.sleep(5)"
)


class InstanceLockTests(unittest.TestCase):
    def test_second_process_is_refused(self):
        name = "KxkoTestLock-" + uuid.uuid4().hex[:12]
        command = [sys.executable, "-c", SCRIPT.format(root=str(ROOT), name=name)]
        holder = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )

        def cleanup_holder():
            if holder.poll() is None:
                holder.terminate()
                try:
                    holder.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    holder.kill()
                    holder.wait(timeout=10)
            for stream in (holder.stdout, holder.stderr):
                if stream is not None:
                    stream.close()

        self.addCleanup(cleanup_holder)
        self.assertEqual(holder.stdout.readline().strip(), "READY")
        second = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; "
                    f"sys.path.insert(0, r'{ROOT}'); "
                    "from kxko_runtime.instance_lock import acquire_agent_instance; "
                    f"sys.exit(0 if acquire_agent_instance('{name}') else 3)"
                ),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        self.assertEqual(second.returncode, 3, second.stderr)
        holder.terminate()
        holder.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
