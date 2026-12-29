"""Private process-pool protocol. Input and output are bounded JSON lines."""

from __future__ import annotations

import json
import resource
import sys

# DuckDB's own budget for the spill files of one job's connection. A family tree's data
# quality view over a 7 MB ledger spilled about 200 MiB at the 512 MB memory limit.
SPILL_LIMIT_BYTES = 512 * 1024**2
# Bounds scratch disk: no file the worker writes may grow past this. DuckDB fills each
# spill file from its lowest free slot, so a spill file never outgrows the spill budget;
# a written source must also stay within the 128 MB source limit, checked afterwards.
FILE_SIZE_LIMIT_BYTES = SPILL_LIMIT_BYTES + 128 * 1024**2


def main() -> None:
    """Apply a whole-process ceiling before importing any analytics engine."""
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_SIZE_LIMIT_BYTES, FILE_SIZE_LIMIT_BYTES))
    from duckdb import OutOfMemoryException

    from cognis.core.evaluation_runtime import PASSED_ERRORS
    from cognis.core.rich_evaluation import evaluate_job, over_result_limit
    from cognis.data_sql import SQL_ERRORS, SQLError, SQLUserError

    while line := sys.stdin.buffer.readline(32_000_001):
        if len(line) > 32_000_000 or not line.endswith(b"\n"):
            return
        try:
            job = json.loads(line)
            value = evaluate_job(job)
            output = json.dumps({"value": value}, allow_nan=False, separators=(",", ":"))
            if over_result_limit(job, value):
                output = '{"error":"evaluation_output_limit"}'
        except (MemoryError, OutOfMemoryException):
            sys.stdout.write('{"error":"evaluation_memory_limit"}\n')
            sys.stdout.flush()
            return
        except SQLUserError as exc:
            output = json.dumps(
                {"error": str(exc), "message": exc.message, "details": exc.details or None}
            )
        except SQLError as exc:
            output = json.dumps({"error": str(exc), "details": exc.details})
        except ValueError as exc:
            output = json.dumps(
                {
                    "error": str(exc)
                    if str(exc) in PASSED_ERRORS or str(exc) in SQL_ERRORS
                    else "evaluation_failed"
                }
            )
        except Exception:
            # The worker boundary deliberately hides data-bearing engine errors.
            output = '{"error":"evaluation_failed"}'
        sys.stdout.write(output + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
