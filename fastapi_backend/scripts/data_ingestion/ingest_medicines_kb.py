"""Ingest unified_salts_kb.jsonl (11,385 unique salts) into Qdrant 'medicines_kb'."""

import json
import sys
import uuid
from pathlib import Path

from fastembed import TextEmbedding
from qdrant_client import QdrantClient
from qdrant_client.http import models

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BACKEND_DIR))

JSONL_PATH = BACKEND_DIR / "datasets" / "new_medicine_pipeline" / "unified_salts_kb.jsonl"
QDRANT_STORAGE = BACKEND_DIR / "data" / "qdrant_storage"
COLLECTION_NAME = "medicines_kb"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
BATCH_SIZE = 128

PAYLOAD_INDEX_FIELDS = [
    ("canonical_salt_key", models.PayloadSchemaType.KEYWORD),
    ("therapeutic_categories", models.PayloadSchemaType.KEYWORD),
    ("schedule_class", models.PayloadSchemaType.KEYWORD),
    ("is_nlem_essential", models.PayloadSchemaType.BOOL),
    ("contains_paracetamol", models.PayloadSchemaType.BOOL),
]


def run_ingestion() -> None:
    if not JSONL_PATH.exists():
        raise FileNotFoundError(f"Dataset not found at {JSONL_PATH}")

    print(f"[1/4] Loading FastEmbed model ({EMBEDDING_MODEL})...")
    embed_model = TextEmbedding(model_name=EMBEDDING_MODEL)

    print(f"[2/4] Initializing Qdrant at {QDRANT_STORAGE}...")
    QDRANT_STORAGE.mkdir(parents=True, exist_ok=True)
    client = QdrantClient(path=str(QDRANT_STORAGE))

    if not client.collection_exists(COLLECTION_NAME):
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE),
        )
        print(f"      Created collection '{COLLECTION_NAME}'.")
    else:
        print(f"      Collection '{COLLECTION_NAME}' already exists (upserting).")

    for field_name, field_schema in PAYLOAD_INDEX_FIELDS:
        try:
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name=f"metadata.{field_name}",
                field_schema=field_schema,
            )
        except Exception:
            pass

    print(f"[3/4] Reading and embedding {JSONL_PATH.name}...")
    items = []
    with open(JSONL_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))

    total = len(items)
    print(f"      Loaded {total:,} unique salt records.")

    for start in range(0, total, BATCH_SIZE):
        batch = items[start : start + BATCH_SIZE]
        texts = [item.get("embed_text") or item.get("canonical_salt_name") or "" for item in batch]
        embeddings = list(embed_model.embed(texts))

        points = []
        for item, text_val, emb in zip(batch, texts, embeddings):
            salt_key = item["canonical_salt_key"]
            metadata = {k: v for k, v in item.items() if k != "embed_text"}
            points.append(
                models.PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{COLLECTION_NAME}_{salt_key}")),
                    vector=emb.tolist(),
                    payload={"text": text_val, "metadata": metadata},
                )
            )

        client.upsert(collection_name=COLLECTION_NAME, points=points)
        if (start // BATCH_SIZE + 1) % 10 == 0 or (start + len(batch)) == total:
            print(f"      Upserted {start + len(batch):,}/{total:,} points...")

    info = client.get_collection(COLLECTION_NAME)
    print(f"[4/4] Done! '{COLLECTION_NAME}' points count: {info.points_count:,}")


if __name__ == "__main__":
    run_ingestion()
