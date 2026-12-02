#!/usr/bin/env python3
"""
LabDefense Copilot - Невидимий помічник для захисту лабораторних робіт онлайн.
"""
import sys
import asyncio
import argparse

if sys.platform == "win32" and sys.version_info < (3, 14):
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from labdefense.main import main, run_cli_ask, run_cli_chat, run_check_models


def parse_args():
    parser = argparse.ArgumentParser(
        description="LabDefense Copilot — асистент для захисту лабораторних та вільного Q&A"
    )
    parser.add_argument(
        "--ask",
        type=str,
        help="Швидко задати питання в терміналі (з урахуванням контексту лаби)",
    )
    parser.add_argument(
        "--chat",
        action="store_true",
        help="Запустити інтерактивний чат у терміналі",
    )
    parser.add_argument(
        "--check-models",
        action="store_true",
        help="Показати підтримувані моделі Gemini та ланцюжок fallback",
    )
    parser.add_argument(
        "--mode",
        choices=["chat", "defense", "dub"],
        default="chat",
        help="Режим відповідей для --ask / --chat (за замовчуванням: chat)",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Тимчасово перевизначити модель Gemini",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.check_models:
        run_check_models(model_override=args.model)
    elif args.ask:
        run_cli_ask(args.ask, mode=args.mode, model_override=args.model)
    elif args.chat:
        run_cli_chat(mode=args.mode, model_override=args.model)
    else:
        main()
