"""Log in to Claude with your own Pro or Max plan: python -m app.claude_login

Only for AI_PROVIDER=claude_pro, on your own computer. It opens Anthropic's login page in the
browser. Claude Code keeps the login in your home folder; this app never sees or stores it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path


def _program() -> Path:
    import claude_agent_sdk

    name = "claude.exe" if sys.platform == "win32" else "claude"
    return Path(claude_agent_sdk.__file__).parent / "_bundled" / name


def main() -> int:
    try:
        from app.ai.claude_pro import clean_environment

        program = _program()
    except ImportError:
        print("The Claude Agent SDK is missing. Run: pip install -r requirements-dev.txt")
        return 1
    env = os.environ | clean_environment(os.environ)
    login = subprocess.run([program, "auth", "login", "--claudeai"], env=env, check=False)  # noqa: S603
    if login.returncode:
        print("The login did not succeed.")
        return 1
    status = subprocess.run(  # noqa: S603
        [program, "auth", "status"], env=env, check=False, capture_output=True, text=True
    )
    try:
        logged_in = json.loads(status.stdout).get("loggedIn") is True
    except ValueError:
        logged_in = False
    if not logged_in:
        print("Claude does not report a login. Please try again.")
        return 1
    print("Logged in with your Claude plan. Set AI_PROVIDER=claude_pro in .env.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
