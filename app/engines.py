"""Pluggable model adapters: local CLIs (Codex/CodeBuddy/WorkBuddy), OpenAI-compatible API, or offline none."""
import json
import os
import re
import shutil
import signal
import subprocess
import urllib.error
import urllib.request
from pathlib import Path


def _openai_cfg():
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    model = os.environ.get("OPENAI_MODEL", "").strip() or "gpt-4o-mini"
    return base_url, api_key, model


def resolve(provider):
    if provider == "none":
        return ["none"], {}, "离线规则模式"
    if provider == "openai_compat":
        base_url, api_key, model = _openai_cfg()
        if not base_url:
            raise ValueError("未配置 OPENAI_BASE_URL，请在 .env 或环境变量中填写 OpenAI 兼容接口地址（如 DeepSeek / Ollama）")
        return ["openai_compat", base_url, model], ({"OPENAI_API_KEY": api_key} if api_key else {}), f"OpenAI 兼容 ({model})"
    if provider == "codex":
        candidates = [os.environ.get("WORKBENCH_CODEX_BIN", "")]
        for app in ("ChatGPT.app", "Codex.app"):
            candidates += ["/Applications/"+app+"/Contents/Resources/codex-cli/bin/codex", "/Applications/"+app+"/Contents/Resources/codex"]
        candidates += [shutil.which("codex") or ""]
        for f in candidates:
            if f and Path(f).is_file() and os.access(f, os.X_OK):
                return [f], {}, "Codex"
        raise ValueError("未找到本机 Codex，请先完成安装和登录，或切换为 OpenAI 兼容 API / 离线规则模式")
    if provider in ("codebuddy", "workbuddy"):
        command = shutil.which("codebuddy")
        if not command:
            local_cb = Path.home() / ".local/bin/codebuddy"
            if local_cb.is_file() and os.access(local_cb, os.X_OK):
                command = str(local_cb)
        if command:
            return [command], {}, "CodeBuddy CLI"
        if provider == "workbuddy":
            wb_cmd = shutil.which("workbuddy")
            if wb_cmd:
                return [wb_cmd], {}, "WorkBuddy"
            base = Path("/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli")
            entry = base / "bin/codebuddy"
            lite = base / "dist/codebuddy-lite-wb.mjs"
            node = shutil.which("node")
            if entry.exists() and lite.exists() and node:
                return [node, str(entry)], {"CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1"}, "WorkBuddy"
        raise ValueError("未找到本机 CodeBuddy CLI，请先完成安装登录，或切换为 OpenAI 兼容 API / 离线规则模式")
    raise ValueError(f"不支持的模型引擎：{provider}")


def availability(provider):
    labels = {
        "none": "离线规则模式",
        "openai_compat": "OpenAI 兼容 API",
        "codex": "Codex",
        "workbuddy": "WorkBuddy",
        "codebuddy": "CodeBuddy CLI",
    }
    try:
        _, _, label = resolve(provider)
        canonical = "codebuddy" if label == "CodeBuddy CLI" else provider
        msg = "离线模式已启用，无需 API 或登录" if provider == "none" else "已找到可用引擎配置，点击连接指示可实测状态"
        return {"installed": True, "provider": canonical, "label": label, "message": msg}
    except ValueError as e:
        return {"installed": False, "provider": provider, "label": labels.get(provider, provider), "message": str(e)}


def safe_error(s):
    s = re.sub(r"\x1b\[[0-9;]*m", "", str(s or ""))
    s = re.sub(r"(?i)bearer\s+[^\s\"']+|gk_live_[\w-]+|sk-[\w-]{12,}", "[凭证已隐藏]", s)
    s = re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|cookie)[\"\s]*[:=][\"\s]*)[^\s\"&,}]+', r'\1[凭证已隐藏]', s)
    s = re.sub(r'(?i)([?&](?:token|key|api[_-]?key|access[_-]?token|secret)=)[^&\s\"\')]+', r'\1[凭证已隐藏]', s)
    lines = [x for x in s.splitlines() if x.strip() and not re.search(r"^\s*(WARN|warning:)", x, re.I)]
    return " ".join(lines[-5:])[:700]


def _extract_first_json_object(text: str):
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text, i)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise json.JSONDecodeError("No JSON object found", text, 0)


def _run_subprocess_group(args, *, input_text, timeout, cwd, env):
    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        raise


def _run_openai_compat(prompt, schema, directory, timeout=120):
    base_url, api_key, model = _openai_cfg()
    if not base_url:
        raise ValueError("未配置 OPENAI_BASE_URL，无法调用 OpenAI 兼容接口")
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    body = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": "只输出一个合法 JSON 对象，不要 markdown 代码块或额外解释。"},
            {"role": "user", "content": prompt + "\n\n【JSON Schema】\n" + json.dumps(schema, ensure_ascii=False)},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise ValueError(f"OpenAI 兼容接口 HTTP {e.code}：{safe_error(detail)}")
    except Exception as e:
        raise ValueError(f"OpenAI 兼容接口调用失败：{safe_error(str(e))}")
    try:
        parsed = json.loads(raw)
        content = parsed["choices"][0]["message"]["content"]
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(content).strip())
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return _extract_first_json_object(text)
    except Exception:
        raise ValueError("OpenAI 兼容接口未返回合法 JSON 对象")


def run(provider, prompt, schema, directory, timeout=180):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    (directory/"prompt.txt").write_text(prompt, encoding="utf-8")
    (directory/"schema.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    if provider == "none":
        raise ValueError("当前为离线规则模式（未启用 AI 引擎），可在系统设置中切换为 OpenAI 兼容 API 或本机 CLI")
    if provider == "openai_compat":
        return _run_openai_compat(prompt, schema, directory, timeout=timeout)
    command, extra_env, label = resolve(provider)
    env = dict(os.environ, **extra_env)
    env.pop("PYTHONPATH", None)
    if provider == "codex":
        output = directory/"response.json"
        args = command + ["exec", "--ephemeral", "--json", "--color", "never", "--sandbox", "read-only", "--skip-git-repo-check", "--cd", str(directory), "--output-schema", str(directory/"schema.json"), "--output-last-message", str(output), "-"]
        run_input = prompt
    else:
        args = command + ["--print", "--output-format", "json"]
        if label == "CodeBuddy CLI":
            args += ["--model", "deepseek-v4.1-flash"]
        args += ["--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence"]
        run_input = prompt + "\n\n【强制输出格式】严禁调用任何工具，仅输出一个合法 JSON 对象（不要任何解释或额外文字），必须严格符合以下 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False)
    try:
        rc, stdout, stderr = _run_subprocess_group(args, input_text=run_input, timeout=timeout, cwd=directory, env=env)
    except subprocess.TimeoutExpired:
        raise ValueError(label+" 生成超时，未自动重试；可查看本次提示词后再决定是否重试")
    (directory/"engine.log").write_text(safe_error(stderr), encoding="utf-8")
    if rc:
        message = safe_error(stderr or stdout)
        raise ValueError(label+" 调用未完成："+(message or "请检查本机登录与可用额度"))
    try:
        if provider == "codex":
            result = json.loads(output.read_text(encoding="utf-8"))
        else:
            try:
                parsed = json.loads(stdout)
            except json.JSONDecodeError:
                # Some packaged CLIs print a diagnostic line before the JSON result.
                messages = []
                for line in stdout.splitlines():
                    try:
                        item = json.loads(line)
                        if isinstance(item, dict) and any(k in item for k in ("result", "structured_output", "is_error")):
                            messages.append(item)
                    except json.JSONDecodeError:
                        pass
                if not messages:
                    if re.search(r"login|log in|sign in|auth|登录|授权", stdout + "\n" + stderr, re.I):
                        raise ValueError(label+" 尚未完成本机引擎授权，请在自己的 CodeBuddy CLI 内登录后重新测试")
                    raise ValueError(label+" 没有返回JSON响应，请检查本机引擎入口与当前版本；本次未写入选题")
                parsed = messages[-1]
            if isinstance(parsed, list):
                res_items = [x for x in parsed if isinstance(x, dict) and x.get("type") == "result"]
                if not res_items:
                    res_items = [x for x in parsed if isinstance(x, dict) and any(k in x for k in ("result", "structured_output", "is_error"))]
                if not res_items:
                    raise ValueError(label+" 没有返回JSON结果项，本次未写入选题")
                result = res_items[-1]
            else:
                result = parsed
            if not isinstance(result, dict):
                raise ValueError(label+" 返回非对象响应，本次未写入选题")
            if result.get("is_error"):
                raise ValueError(label+" 返回错误："+safe_error(str(result.get("result", "请检查登录"))))
            if result.get("structured_output") is not None:
                result = result["structured_output"]
            elif result.get("result") is not None:
                result = result["result"]
            if isinstance(result, str):
                text = re.sub(r"^```(?:json)?\s*|\s*```$", "", result.strip())
                try:
                    result = json.loads(text)
                except json.JSONDecodeError:
                    result = _extract_first_json_object(text)
    except (OSError, json.JSONDecodeError):
        raise ValueError(label+" 没有返回可验证的结构化结果，本次未写入选题")
    return result


TOPIC_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {"topics": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {"title": {"type": "string"}, "references": {"type": "array", "items": {"type": "string"}}}, "required": ["title", "references"]}}}, "required": ["topics"]}

TOPIC_ANALYSIS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "topic_essence": {"type": "string"},
        "fit_verdict": {"type": "string", "enum": ["推荐做", "可改造做", "谨慎避坑"]},
        "fit_reason": {"type": "string"},
        "audience_risk": {"type": "string"},
        "angles": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "hook_idea": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["title", "hook_idea", "why"],
            },
        },
        "watch_focus": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["topic_essence", "fit_verdict", "fit_reason", "audience_risk", "angles", "watch_focus", "summary"],
}

TRANSCRIPT_PROOFREAD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "start": {"type": ["number", "null"]},
                    "end": {"type": ["number", "null"]},
                    "text": {"type": "string"},
                },
                "required": ["start", "end", "text"],
            },
        },
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "wrong": {"type": "string"},
                    "right": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["wrong", "right", "reason"],
            },
        },
        "uncertainties": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "sec": {"type": ["number", "null"]},
                    "text": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["sec", "text", "reason"],
            },
        },
    },
    "required": ["segments", "corrections", "uncertainties"],
}

DISSECT_REPORT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hook_quote": {"type": "string"},
        "hook_type": {"type": "string"},
        "structure_segments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "span": {"type": "string"},
                    "part": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["span", "part", "detail"],
            },
        },
        "copyable_lines": {"type": "array", "items": {"type": "string"}},
        "replication_anchors": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "cover": {"type": "string"},
                "title": {"type": "string"},
                "hook_3s": {"type": "string"},
            },
            "required": ["cover", "title", "hook_3s"],
        },
        "pitfalls": {"type": "array", "items": {"type": "string"}},
        "script_notes": {"type": "string"},
    },
    "required": ["hook_quote", "hook_type", "structure_segments", "copyable_lines", "replication_anchors", "pitfalls", "script_notes"],
}

COCREATE_QUESTIONS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "dimension": {"type": "string"},
                    "question": {"type": "string"},
                },
                "required": ["dimension", "question"],
            },
        },
    },
    "required": ["questions"],
}

COCREATE_ANGLES_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "angles": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "insight": {"type": "string"},
                    "resonance": {"type": "string"},
                    "avoid_anxiety": {"type": "string"},
                    "hook_2s": {"type": "string"},
                },
                "required": ["id", "title", "insight", "resonance", "avoid_anxiety", "hook_2s"],
            },
        },
        "followup_question": {"type": "string"},
    },
    "required": ["angles", "followup_question"],
}

COCREATE_OUTLINE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outline_text": {"type": "string"},
        "hook_2s": {"type": "string"},
        "hook_visual": {"type": "string"},
        "cta_follow": {"type": "string"},
        "publish_title": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["outline_text", "hook_2s", "hook_visual", "cta_follow", "publish_title", "hashtags"],
}

COCREATE_SCRIPT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "script": {"type": "string"},
        "hook_2s": {"type": "string"},
        "hook_visual": {"type": "string"},
        "cta_follow": {"type": "string"},
        "publish_title": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["script", "hook_2s", "hook_visual", "cta_follow", "publish_title", "hashtags"],
}
