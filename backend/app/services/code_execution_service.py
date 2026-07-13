import httpx
from fastapi import HTTPException, status

from app.config import get_settings

JUDGE0_BASE_URL = "https://judge0-ce.p.rapidapi.com"
JUDGE0_HOST = "judge0-ce.p.rapidapi.com"

# Judge0 CE numeric language ids for the languages offered in the question builder
# (src/components/admin/QuestionBank.tsx CODING_LANGUAGES).
LANGUAGE_IDS = {
    "python": 71,
    "javascript": 63,
    "typescript": 74,
    "java": 62,
    "cpp": 54,
    "c": 50,
    "go": 60,
}

MAX_CODE_LENGTH = 20000
MAX_OUTPUT_LENGTH = 5000
MAX_TEST_CASES = 10
REQUEST_TIMEOUT_SECONDS = 15.0


class CodeExecutionError(HTTPException):
    """Raised for any code-execution failure; the router lets it propagate as its HTTP
    response, so callers never see raw httpx/Judge0 exceptions or stack traces."""


def _headers() -> dict:
    settings = get_settings()
    if not settings.judge0_api_key:
        raise CodeExecutionError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Code execution is not configured yet. Set JUDGE0_API_KEY to enable it.",
        )
    return {
        "X-RapidAPI-Key": settings.judge0_api_key,
        "X-RapidAPI-Host": JUDGE0_HOST,
        "Content-Type": "application/json",
    }


async def _submit(code: str, language: str, stdin: str) -> dict:
    language_id = LANGUAGE_IDS.get((language or "").lower())
    if not language_id:
        raise CodeExecutionError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported programming language: {language or '(none set on this question)'}",
        )

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{JUDGE0_BASE_URL}/submissions",
                params={"base64_encoded": "false", "wait": "true"},
                headers=_headers(),
                json={"source_code": code, "language_id": language_id, "stdin": stdin},
            )
    except httpx.TimeoutException:
        raise CodeExecutionError(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Code execution timed out. Please try again.",
        )
    except httpx.HTTPError:
        raise CodeExecutionError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Couldn't reach the code execution service. Please try again.",
        )

    if response.status_code in (401, 403):
        raise CodeExecutionError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Code execution is temporarily unavailable.",
        )
    if response.status_code == 429:
        raise CodeExecutionError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Code execution is receiving too many requests right now. Please try again in a moment.",
        )
    if response.status_code >= 400:
        raise CodeExecutionError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The code execution service returned an unexpected error. Please try again.",
        )

    try:
        return response.json()
    except ValueError:
        raise CodeExecutionError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The code execution service returned an unexpected response. Please try again.",
        )


async def run_code(code: str, language: str, test_cases: list[dict]) -> dict:
    """Runs `code` under Judge0. With no test_cases, executes once and returns raw
    stdout/stderr. With test_cases (each {"input", "expected_output"}), runs once per case
    and reports pass/fail per case — this is a "try it out" console, not exam grading; final
    submission scoring is untouched (see app/exam_service.grade_answer)."""
    code = code[:MAX_CODE_LENGTH]

    if not test_cases:
        result = await _submit(code, language, "")
        return {
            "stdout": (result.get("stdout") or "")[:MAX_OUTPUT_LENGTH],
            "stderr": (result.get("stderr") or result.get("compile_output") or "")[:MAX_OUTPUT_LENGTH],
            "test_results": [],
            "all_passed": None,
        }

    test_results = []
    for case in test_cases[:MAX_TEST_CASES]:
        stdin = str(case.get("input", ""))
        expected = str(case.get("expected_output", "")).strip()
        result = await _submit(code, language, stdin)
        stderr = result.get("stderr") or result.get("compile_output") or ""
        actual = (result.get("stdout") or "").strip()
        test_results.append({
            "input": stdin,
            "expected_output": expected,
            "actual_output": (actual if not stderr else stderr)[:MAX_OUTPUT_LENGTH],
            "passed": not stderr and actual == expected,
        })

    return {
        "stdout": "",
        "stderr": "",
        "test_results": test_results,
        "all_passed": all(t["passed"] for t in test_results),
    }
