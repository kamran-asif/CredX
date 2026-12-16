import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from openai import OpenAI

from ..config import fault_config, get_settings

KB_PATH = Path(__file__).resolve().parents[1] / "data" / "knowledge_base.json"


STOPWORDS = {
    "a", "an", "the", "is", "are", "am", "was", "were", "be", "been", "being",
    "it", "its", "this", "that", "these", "those", "i", "you", "we", "they", "he", "she",
    "me", "my", "our", "your", "their", "to", "of", "in", "on", "for", "with", "at", "by",
    "from", "up", "about", "into", "over", "after", "and", "or", "but", "if", "so", "as",
    "yes", "yeah", "ok", "okay", "sure", "please", "hi", "hello", "hey", "can", "could",
    "would", "should", "will", "shall", "do", "does", "did", "have", "has", "had", "let",
}


def _tokenize(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS and len(t) > 1]


class KnowledgeBaseRAG:
    """
    Hybrid semantic + lexical RAG over CredResolve's product, pricing, compliance,
    and competitor knowledge base.
    - Primary: OpenAI text-embedding-3-small cosine similarity
    - Fallback: Local TF-IDF cosine similarity (zero-latency, resilient to API failures)
    """

    def __init__(self) -> None:
        self.raw_kb: Dict[str, Any] = {}
        self.chunks: List[Dict[str, Any]] = []
        self.embeddings: Optional[np.ndarray] = None
        self.idf: Dict[str, float] = {}
        self.chunk_tf: List[Dict[str, float]] = []
        self.embedding_mode: str = "lexical_tfidf"
        self.reload()

    def reload(self) -> Dict[str, Any]:
        with open(KB_PATH, "r", encoding="utf-8") as f:
            self.raw_kb = json.load(f)

        chunks: List[Dict[str, Any]] = []
        comp = self.raw_kb.get("company", {})
        chunks.append({
            "id": "company_overview",
            "category": "company",
            "title": "CredResolve Company Overview",
            "text": (
                f"{comp.get('name')} ({comp.get('legal_entity')}), HQ: {comp.get('headquarters')}. "
                f"{comp.get('mission')} Certifications: {', '.join(comp.get('certifications', []))}."
            ),
        })

        for p in self.raw_kb.get("products", []):
            chunks.append({
                "id": f"product_{p['id']}",
                "category": "product",
                "title": p["name"],
                "text": (
                    f"Product: {p['name']} (ID: {p['id']}). Buckets: {', '.join(p['buckets'])}. "
                    f"Ideal for: {', '.join(p['ideal_for'])}. {p['description']} "
                    f"Key benefits: {'; '.join(p['key_benefits'])}."
                ),
            })

        for plan in self.raw_kb.get("pricing_plans", []):
            chunks.append({
                "id": f"pricing_{plan['id']}",
                "category": "pricing",
                "title": f"Pricing - {plan['name']}",
                "text": (
                    f"{plan['name']}: Target volume {plan['target_volume']}. "
                    f"Monthly platform fee: Rs {plan['monthly_platform_fee_inr']:,}/month. "
                    f"Voice AI: Rs {plan['voice_ai_per_min_inr']}/min. "
                    f"Digital nudges: Rs {plan['digital_nudge_per_msg_inr']}/msg. "
                    f"Included modules: {', '.join(plan['included_modules'])}. "
                    f"Deployment time: {plan['deployment_time']}."
                ),
            })

        pilot = self.raw_kb.get("pilot_offer", {})
        if pilot:
            chunks.append({
                "id": "pricing_pilot",
                "category": "pricing",
                "title": pilot.get("name", "30-Day Pilot"),
                "text": (
                    f"{pilot.get('name')}: Fee Rs {pilot.get('fee_inr', 75000):,}. "
                    f"Scope: {pilot.get('scope')}. Waiver rule: {pilot.get('waiver_rule')}. "
                    f"Success metrics: {pilot.get('success_metrics')}."
                ),
            })

        disc = self.raw_kb.get("discount_policy", {})
        if disc:
            chunks.append({
                "id": "policy_discount",
                "category": "policy",
                "title": "Discount Authorization Policy",
                "text": (
                    f"Max AI-authorized discount: {disc.get('max_ai_authorized_discount_pct', 10)}%. "
                    f"Authorized conditions: {'; '.join(disc.get('authorized_conditions', []))}. "
                    f"Strict rule: {disc.get('unauthorized_rule')}."
                ),
            })

        for c in self.raw_kb.get("compliance_and_security", []):
            chunks.append({
                "id": f"compliance_{re.sub(r'[^a-z0-9]+', '_', c['topic'].lower())}",
                "category": "compliance",
                "title": c["topic"],
                "text": f"{c['topic']}: {c['details']}",
            })

        for b in self.raw_kb.get("competitor_battlecards", []):
            chunks.append({
                "id": f"competitor_{re.sub(r'[^a-z0-9]+', '_', b['competitor'].lower())}",
                "category": "competitor",
                "title": f"Competitor Comparison vs {b['competitor']}",
                "text": (
                    f"Competitor: {b['competitor']}. Context: {b['positioning']} "
                    f"CredResolve advantages: {'; '.join(b['credresolve_advantages'])}."
                ),
            })

        for obj in self.raw_kb.get("objection_handling", []):
            clean_ans = (
                obj["response_guidance"]
                .replace("Position CredResolve as", "CredResolve works as")
                .replace("Recommend a", "You can start with a")
                .replace("Offer a", "We offer a")
                .replace("Anchor on", "We focus on")
                .replace("Mention the", "You can also leverage our")
            )
            chunks.append({
                "id": f"objection_{re.sub(r'[^a-z0-9]+', '_', obj['objection'].lower())[:32]}",
                "category": "faq",
                "title": obj["objection"],
                "text": clean_ans,
            })

        self.chunks = chunks
        self._build_tfidf()
        self.embeddings = None
        self.embedding_mode = "lexical_tfidf"
        return {"chunks_loaded": len(self.chunks), "mode": self.embedding_mode}

    def _build_tfidf(self) -> None:
        n_docs = max(len(self.chunks), 1)
        df: Dict[str, int] = {}
        self.chunk_tf = []
        for ch in self.chunks:
            tokens = _tokenize(f"{ch['title']} {ch['text']}")
            tf: Dict[str, float] = {}
            for t in tokens:
                tf[t] = tf.get(t, 0.0) + 1.0
            total = max(len(tokens), 1)
            for t in tf:
                tf[t] /= total
                df[t] = df.get(t, 0) + 1
            self.chunk_tf.append(tf)
        self.idf = {t: math.log((n_docs + 1) / (freq + 1)) + 1.0 for t, freq in df.items()}

    def _ensure_openai_embeddings(self) -> bool:
        settings = get_settings()
        if not settings.has_native_openai_embeddings or fault_config.simulate_llm_failure or fault_config.force_fallback_mode:
            return False
        if self.embeddings is not None:
            return True
        try:
            client = OpenAI(api_key=settings.openai_api_key, timeout=10.0)
            texts = [f"{c['title']}\n{c['text']}" for c in self.chunks]
            resp = client.embeddings.create(model=settings.openai_embedding_model, input=texts)
            vecs = np.array([d.embedding for d in resp.data], dtype=np.float32)
            norms = np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-10
            self.embeddings = vecs / norms
            self.embedding_mode = f"openai:{settings.openai_embedding_model}"
            return True
        except Exception:
            self.embeddings = None
            self.embedding_mode = "lexical_tfidf"
            return False

    def _lexical_scores(self, query: str) -> List[float]:
        q_tokens = _tokenize(query)
        if not q_tokens:
            return [0.0] * len(self.chunks)
        q_tf: Dict[str, float] = {}
        for t in q_tokens:
            q_tf[t] = q_tf.get(t, 0.0) + 1.0
        q_vec = {t: (cnt / len(q_tokens)) * self.idf.get(t, 1.0) for t, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) + 1e-10

        scores: List[float] = []
        for tf in self.chunk_tf:
            dot = 0.0
            d_norm_sq = 0.0
            for t, val in tf.items():
                w = val * self.idf.get(t, 1.0)
                d_norm_sq += w * w
                if t in q_vec:
                    dot += w * q_vec[t]
            scores.append(dot / (q_norm * (math.sqrt(d_norm_sq) + 1e-10)))
        return scores

    def search(self, query: str, top_k: int = 4) -> Tuple[List[Dict[str, Any]], str]:
        """Return top_k matching KB chunks and the retrieval mode used."""
        lex_scores = self._lexical_scores(query)
        mode = "lexical_tfidf"

        if self._ensure_openai_embeddings():
            try:
                settings = get_settings()
                client = OpenAI(api_key=settings.openai_api_key, timeout=8.0)
                q_resp = client.embeddings.create(model=settings.openai_embedding_model, input=[query])
                q_vec = np.array(q_resp.data[0].embedding, dtype=np.float32)
                q_vec = q_vec / (np.linalg.norm(q_vec) + 1e-10)
                sem_scores = (self.embeddings @ q_vec).tolist()
                combined = [0.75 * s + 0.25 * l for s, l in zip(sem_scores, lex_scores)]
                mode = f"hybrid:{settings.openai_embedding_model}+tfidf"
            except Exception:
                combined = lex_scores
                mode = "lexical_tfidf_fallback"
        else:
            combined = lex_scores

        ranked = sorted(enumerate(combined), key=lambda x: x[1], reverse=True)[:top_k]
        results = []
        for idx, score in ranked:
            item = dict(self.chunks[idx])
            item["score"] = round(float(score), 4)
            results.append(item)
        return results, mode


rag_service = KnowledgeBaseRAG()
