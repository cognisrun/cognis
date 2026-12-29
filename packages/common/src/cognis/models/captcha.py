"""Wire contract of executor-to-controller captcha solving.

A captcha-capable tool call carries ``runtime_metadata[CAPTCHA_BINDING_KEY] =
{"binding_id": <token>}`` only when the controller connection that dispatched
it may solve captchas. The executor then sends ``captcha.solve`` on that
connection with ``call_id``, ``binding_id`` and the request fields:
``kind`` (``grid`` | ``points`` | ``text``), ``image_b64``, ``mime``
(``image/png`` | ``image/jpeg``), ``instruction``, ``grid`` (``{"rows",
"cols"}`` for grids) and ``provider`` (``recaptcha`` | ``hcaptcha`` |
``other``). The result is ``{"ok", "tiles", "points", "text", "error"}``.
Tools receive the executor-local callable under ``CAPTCHA_SOLVE_RPC_KEY``.
"""

from __future__ import annotations

CAPTCHA_SOLVE_METHOD = "captcha.solve"
CAPTCHA_CANCEL_METHOD = "captcha.cancel"
CAPTCHA_BINDING_KEY = "captcha_solving"
CAPTCHA_SOLVE_RPC_KEY = "_captcha_solve_rpc"

CAPTCHA_MAX_SOLVES_PER_CALL = 8
CAPTCHA_MAX_IMAGE_BYTES = 2 * 1024 * 1024
CAPTCHA_MAX_INSTRUCTION_CHARS = 500
# Controller-side limit for one request, including one re-ask for an invalid answer.
CAPTCHA_SOLVE_TIMEOUT_SECONDS = 45.0
