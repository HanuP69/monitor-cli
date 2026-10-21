import os
import glob
import re
from typing import List, Dict, Any
from qdrant_client import QdrantClient
from qdrant_client.http import models
from sentence_transformers import SentenceTransformer

QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", 6333))
COLLECTION_NAME = "nexus_knowledge"

class KnowledgeRAG:
    def __init__(self):
        self.client = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)
        self.encoder = SentenceTransformer("all-MiniLM-L6-v2")
        self._init_collection()

    def _init_collection(self):
        collections = self.client.get_collections().collections
        exists = any(c.name == COLLECTION_NAME for c in collections)
        if not exists:
            self.client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=models.VectorParams(
                    size=384,
                    distance=models.Distance.COSINE
                )
            )

    def extract_metadata_from_text(self, content: str) -> str:
        first_line = content.strip().split("\n")[0].lower() if content else ""
        match = re.search(r"Root Cause:\s*([a-zA-Z0-9_-]+)", content, re.IGNORECASE)
        raw_cause = match.group(1).lower().strip() if match else ""
        target = (first_line + " " + raw_cause).strip()
        if "redis" in target:
            return "redis"
        if "mongo" in target or "database" in target:
            return "mongodb"
        if "memory" in target or "leak" in target:
            return "memory_leak"
        if "crash" in target or "payment service" in target or "panic" in target:
            return "payment-service"
        if "traffic" in target or "surge" in target:
            return "traffic"
        return "unspecified"

    def index_directory(self, base_path: str):
        md_files = glob.glob(os.path.join(base_path, "**", "*.md"), recursive=True)
        points = []

        for idx, fpath in enumerate(md_files):
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()

            fname = os.path.basename(fpath)
            doc_type = "postmortem" if "postmortem" in fpath else "runbook"
            vector = self.encoder.encode(content).tolist()
            root_cause = self.extract_metadata_from_text(content)

            points.append(
                models.PointStruct(
                    id=idx + 1,
                    vector=vector,
                    payload={
                        "filename": fname,
                        "doc_type": doc_type,
                        "content": content[:1000],
                        "root_cause": root_cause
                    }
                )
            )

        if points:
            self.client.upsert(
                collection_name=COLLECTION_NAME,
                points=points
            )

    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        query_vector = self.encoder.encode(query).tolist()
        results = self.client.query_points(
            collection_name=COLLECTION_NAME,
            query=query_vector,
            limit=top_k
        ).points

        matches = []
        for r in results:
            matches.append({
                "document": r.payload.get("filename"),
                "similarity": round(float(r.score), 3),
                "rootCause": r.payload.get("root_cause"),
                "snippet": r.payload.get("content", "")[:200]
            })
        return matches
