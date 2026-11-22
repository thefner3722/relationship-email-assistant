"""Registry. Every system is draft(case) -> {draft, prompt_tokens,
completion_tokens, latency_s, model, backend, prompt}. simple and layer0
call the same GEN_PROVIDER/GEN_MODEL; oss calls the open-source path.
All three use the same MAX_DRAFT_TOKENS reply cap. `prompt` is the
exact text sent to the generation model; specificity is derived from it
(metrics.extract_prompt_facts), never from a per-system fact list."""
from . import simple, oss, layer0, bare, assistant

SYSTEMS = {
    "simple": simple.draft,
    "oss": oss.draft,
    "layer0": layer0.draft,
    "bare": bare.draft,
    "assistant": assistant.draft,
    "assistant_rerank": assistant.draft_rerank,
    "assistant_nosearch": assistant.draft_nosearch,
    "assistant_critic": assistant.draft_critic,
    "assistant_check": assistant.draft_check,
    "assistant_nocheck": assistant.draft_nocheck,
    "assistant_m2rule": assistant.draft_m2rule,
    "assistant_m2ask": assistant.draft_m2ask,
    "assistant_m2steps": assistant.draft_m2steps,
    "assistant_m2v4": assistant.draft_m2v4,
    "assistant_m2v5": assistant.draft_m2v5,
    "assistant_m2v6": assistant.draft_m2v6,
    "assistant_m2v7": assistant.draft_m2v7,
    "assistant_m2v8": assistant.draft_m2v8,
    "assistant_m2v9": assistant.draft_m2v9,
    "assistant_m2v10": assistant.draft_m2v10,
    "assistant_m2v11": assistant.draft_m2v11,
    "assistant_m2v12": assistant.draft_m2v12,
    "assistant_m2v13": assistant.draft_m2v13,
    "assistant_m2v14": assistant.draft_m2v14,
    "assistant_m2v15": assistant.draft_m2v15,
    "assistant_m2v16": assistant.draft_m2v16,
    "assistant_m2v17": assistant.draft_m2v17,
    "assistant_m2v18": assistant.draft_m2v18,
    "assistant_m2v11_split": assistant.draft_m2v11_split,
    "assistant_m2v11_rerank": assistant.draft_m2v11_rerank,
    "assistant_m2v11r": assistant.draft_m2v11r,
}
