import asyncio
import json
import os
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

load_dotenv(Path(__file__).with_name(".env"))

app = FastAPI(title="AI Research Assistant")

origins = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in origins if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

jobs: dict[str, asyncio.Queue] = {}
background_tasks: set[asyncio.Task] = set()
JOB_TTL_SECONDS = 300
HEARTBEAT_SECONDS = 15


class ResearchRequest(BaseModel):
    topic: str


RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
DEFAULT_MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
FALLBACK_MODEL = "openrouter/free"


async def ask_llm(role: str, prompt: str, max_tokens: int = 1500) -> str:
    """Calls OpenRouter's free model router if a key is set; otherwise returns a demo response."""
    openrouter_key = os.getenv("OPENROUTER_API_KEY")

    if openrouter_key:
        last_error = "unknown error"
        async with httpx.AsyncClient(timeout=120.0) as client:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                # Last attempt falls back to the generic free router.
                model = os.getenv("OPENROUTER_MODEL", DEFAULT_MODEL) if attempt < MAX_ATTEMPTS else FALLBACK_MODEL
                try:
                    r = await client.post(
                        "https://openrouter.ai/api/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {openrouter_key}",
                            "HTTP-Referer": "http://localhost:5173",
                            "X-Title": "AI Research Assistant",
                        },
                        json={
                            "model": model,
                            "max_tokens": max_tokens * attempt,  # grow budget if a reasoning model ran dry
                            "messages": [
                                {"role": "system", "content": f"You are a {role}."},
                                {"role": "user", "content": prompt},
                            ],
                        },
                    )
                except httpx.HTTPError as e:
                    last_error = f"network error: {e or type(e).__name__}"
                else:
                    if not r.is_error:
                        answer, info = None, ""
                        try:
                            data = r.json()
                            choice = data["choices"][0]
                            answer = (choice["message"].get("content") or "").strip()
                            info = f" (model={data.get('model')}, finish_reason={choice.get('finish_reason')})"
                        except (ValueError, KeyError, IndexError, TypeError):
                            pass
                        if answer:
                            return answer
                        last_error = f"no text returned for the {role} response{info}"
                    else:
                        try:
                            detail = r.json().get("error", {}).get("message", r.text)
                        except ValueError:
                            detail = r.text
                        last_error = f"HTTP {r.status_code}: {str(detail)[:500]}"
                        if r.status_code not in RETRY_STATUSES:
                            break
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(2 * attempt)
        raise RuntimeError(f"OpenRouter request failed ({last_error})")

    await asyncio.sleep(1.2)
    return f"[Demo {role}] Summary for: {prompt[:80]}..."


async def run_agents(job_id: str, topic: str) -> None:
    q = jobs[job_id]

    async def send(event: str, data: dict) -> None:
        await q.put(f"event: {event}\ndata: {json.dumps(data)}\n\n")

    current = "researcher"
    try:
        # 1. Researcher Agent
        await send("agent_update", {"id": "researcher", "status": "running"})
        notes = await ask_llm("Researcher", f"List 6-8 concise key facts and trends about: {topic}")
        await send("agent_update", {"id": "researcher", "status": "done"})

        # 2. Analyst Agent
        current = "analyst"
        await send("agent_update", {"id": "analyst", "status": "running"})
        analysis = await ask_llm("Analyst", f"Analyze opportunities and risks from:\n{notes}")
        await send("agent_update", {"id": "analyst", "status": "done"})

        # 3. Writer Agent
        current = "writer"
        await send("agent_update", {"id": "writer", "status": "running"})
        if os.getenv("OPENROUTER_API_KEY"):
            report = await ask_llm(
                "Report Writer",
                f"Write a clean Markdown report on '{topic}' using:\n{notes}\n\n{analysis}",
                max_tokens=2500,
            )
        else:
            report = (
                f"# {topic}\n\n"
                f"> *Demo Mode (add `OPENROUTER_API_KEY` in `backend/.env` for live AI)*\n\n"
                f"## Key Findings\n- Rapid adoption and innovation in **{topic}**.\n"
                f"- Multi-agent workflows break complex tasks into Research, Analysis, and Writing.\n\n"
                f"## Conclusion\n**{topic}** benefits from clear structure and real-time observability."
            )
        await send("agent_update", {"id": "writer", "status": "done"})
        await send("completed", {"report": report})
    except Exception as e:
        await send("agent_update", {"id": current, "status": "error"})
        await send("error_event", {"message": str(e) or "Research failed. Check the backend logs."})
    finally:
        await q.put(None)
        # Drop the job if nobody ever connected to the stream.
        asyncio.get_running_loop().call_later(JOB_TTL_SECONDS, jobs.pop, job_id, None)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/api/research")
async def start_research(req: ResearchRequest):
    topic = req.topic.strip()
    if not topic:
        raise HTTPException(status_code=400, detail="Topic is required")
    job_id = str(uuid.uuid4())
    jobs[job_id] = asyncio.Queue()
    task = asyncio.create_task(run_agents(job_id, topic))
    background_tasks.add(task)  # keep a reference so it isn't garbage collected
    task.add_done_callback(background_tasks.discard)
    return {"job_id": job_id}


@app.get("/api/research/{job_id}/stream")
async def stream_research(job_id: str):
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_stream():
        q = jobs[job_id]
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"  # stops proxies closing an idle stream
                    continue
                if msg is None:
                    break
                yield msg
        finally:
            jobs.pop(job_id, None)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
