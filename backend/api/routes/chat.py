from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional
import os
import time
from gemini import GeminiClient  # Assuming you have a Gemini SDK client
from qdrant_client import QdrantClient
from qdrant_client.models import Filter, FieldCondition, MatchValue
from app.config import settings

router = APIRouter()

# Initialize clients
gemini_client = GeminiClient(api_key=os.getenv("GEMINI_API_KEY"))
qdrant_client = QdrantClient(
    url=os.getenv("QDRANT_URL"),
    api_key=os.getenv("QDRANT_API_KEY")
)

COLLECTION_NAME = settings.qdrant_collection_name
EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSION = 1536


class ChatQuery(BaseModel):
    query: str
    user_id: Optional[int] = None
    selected_text: Optional[str] = None
    module_filter: Optional[str] = None


class Source(BaseModel):
    module: str
    chapter: str
    section: Optional[str] = None
    url: str
    relevance_score: float


class ChatResponse(BaseModel):
    answer: str
    sources: List[Source]
    conversation_id: str
    processing_time: int
    timestamp: str


@router.post("/query", response_model=ChatResponse)
async def chat_query(query: ChatQuery):
    """
    RAG Chatbot Endpoint using Gemini API
    """
    start_time = time.time()

    try:
        query_text = query.selected_text or query.query

        # Step 1: Generate embedding using Gemini
        embedding_response = gemini_client.embeddings.create(
            model=EMBEDDING_MODEL,
            input=query_text
        )
        query_embedding = embedding_response.data[0].embedding

        # Step 2: Search Qdrant for relevant chunks
        search_filter = None
        if query.module_filter:
            search_filter = Filter(
                must=[FieldCondition(
                    key="module",
                    match=MatchValue(value=query.module_filter)
                )]
            )

        search_results = qdrant_client.search(
            collection_name=COLLECTION_NAME,
            query_vector=query_embedding,
            query_filter=search_filter,
            limit=5
        )

        # Step 3: Build context
        context_parts = []
        sources = []

        for idx, result in enumerate(search_results):
            payload = result.payload
            context_parts.append(
                f"[Source {idx + 1}] ({payload.get('file', payload.get('module', 'unknown'))})\n{payload.get('text', payload.get('content', ''))}\n"
            )
            sources.append(Source(
                module=payload.get('module', 'Unknown'),
                chapter=payload.get('chapter', 'Unknown'),
                section=payload.get('section'),
                url=payload.get('url', '/'),
                relevance_score=round(result.score, 3)
            ))

        context = "\n".join(context_parts)

        # Step 4: Generate answer using Gemini Chat API
        system_prompt = """You are an expert AI assistant for the Physical AI & Humanoid Robotics textbook.
- Answer questions accurately using ONLY the provided context
- Cite sources using [Source N] notation
- Be concise but comprehensive
- Use technical terminology appropriately"""

        user_prompt = f"""Context from the textbook:
{context}

User Question: {query.query}

Please provide a detailed answer based ONLY on the context above. Include source citations."""

        completion = gemini_client.chat.completions.create(
            model=os.getenv("GEMINI_MODEL", "gemini-4"),
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            temperature=0.3,
            max_tokens=800
        )

        answer = completion.choices[0].message.content

        processing_time = int((time.time() - start_time) * 1000)

        return ChatResponse(
            answer=answer,
            sources=sources,
            conversation_id=f"conv_{int(time.time())}",
            processing_time=processing_time,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        )

    except Exception as e:
        print(f"RAG Error: {str(e)}")
        raise HTTPException(status_code=500, detail=f"RAG processing error: {str(e)}")
