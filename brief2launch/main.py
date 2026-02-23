"""Entry point — run the brief2launch agent from the CLI."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

# Ensure project root is on sys.path when invoked as `python main.py`
_PROJECT_ROOT = Path(__file__).parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

# Import after env vars are loaded so model/key defaults work
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import InMemorySessionService  # noqa: E402
from google.genai import types  # noqa: E402

from agent import root_agent  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("brief2launch")


async def _run(brief: str) -> None:
    session_service = InMemorySessionService()
    runner = Runner(
        agent=root_agent,
        app_name="brief2launch",
        session_service=session_service,
    )

    session = await session_service.create_session(
        app_name="brief2launch",
        user_id="cli_user",
    )

    message = types.Content(
        role="user",
        parts=[types.Part(text=brief)],
    )

    print("\n" + "═" * 70)
    print("  brief2launch — Campaign Brief → HubSpot Automation Agent")
    print("═" * 70)
    print(f"\nBrief received ({len(brief)} chars). Starting agent...\n")

    final_text: str | None = None

    async for event in runner.run_async(
        user_id="cli_user",
        session_id=session.id,
        new_message=message,
    ):
        # Stream intermediate tool-call info so the user can see progress
        if hasattr(event, "content") and event.content:
            for part in event.content.parts or []:
                if hasattr(part, "function_call") and part.function_call:
                    fc = part.function_call
                    print(f"  ▶ Calling tool: {fc.name}")
                elif hasattr(part, "function_response") and part.function_response:
                    fr = part.function_response
                    print(f"  ✓ Tool done:    {fr.name}")

        if hasattr(event, "is_final_response") and event.is_final_response():
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if hasattr(part, "text") and part.text:
                        final_text = part.text
                        break

    print("\n" + "═" * 70 + "\n")
    if final_text:
        print(final_text)
    else:
        logger.warning("Agent finished without producing a final text response.")


def _validate_env() -> None:
    required = ["HUBSPOT_API_KEY", "GOOGLE_API_KEY", "HUBSPOT_PORTAL_ID"]
    missing = [v for v in required if not os.environ.get(v)]
    if missing:
        print(
            f"ERROR: Missing required environment variables: {', '.join(missing)}\n"
            "Copy .env.example → .env and fill in your credentials."
        )
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Campaign Brief → HubSpot Automation Agent (Google ADK)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  uv run python main.py --brief 'Run a demo booking campaign for VP Sales...'\n"
            "  uv run python main.py --brief-file example_brief.txt\n"
            "  uv run python main.py  # reads brief.txt by default"
        ),
    )
    parser.add_argument("--brief", type=str, help="Campaign brief as inline text")
    parser.add_argument(
        "--brief-file",
        type=str,
        default="brief.txt",
        help="Path to a text file containing the brief (default: brief.txt)",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Enable DEBUG logging"
    )
    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    _validate_env()

    if args.brief:
        brief = args.brief.strip()
    else:
        brief_path = Path(args.brief_file)
        if not brief_path.exists():
            print(
                f"ERROR: Brief file not found: {brief_path}\n"
                "Use --brief 'text' to pass the brief inline, or create brief.txt."
            )
            sys.exit(1)
        brief = brief_path.read_text(encoding="utf-8").strip()

    if not brief:
        print("ERROR: Campaign brief is empty.")
        sys.exit(1)

    asyncio.run(_run(brief))


if __name__ == "__main__":
    main()
