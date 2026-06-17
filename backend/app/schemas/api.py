from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    daily_token_limit: int = Field(default=20000, ge=0)


class UserUpdate(BaseModel):
    role: str | None = None
    status: str | None = None
    daily_token_limit: int | None = Field(default=None, ge=0)
    password: str | None = None


class ChatIn(BaseModel):
    question: str
    conversation_id: str | None = None
    knowledge_base_id: int | None = None


class SettingsIn(BaseModel):
    rag_mode: str
    llm_provider: str
    llm_model: str
    default_daily_token_limit: int = Field(ge=0)
    siliconflow_api_key: str = ""
    zhipu_api_key: str = ""


class CrawlIn(BaseModel):
    account_name: str
    start_page: int = Field(ge=0)
    end_page: int = Field(ge=0)
    token: str = ""
    cookie: str = ""
    appmsg_token: str = ""
    max_articles: int = Field(default=5, ge=1, le=120)
    knowledge_base_id: int | None = None


class KnowledgeBaseCreate(BaseModel):
    name: str
    description: str = ""


class UserKnowledgeBasesIn(BaseModel):
    knowledge_base_ids: list[int]


class EvalDatasetCreate(BaseModel):
    name: str
    knowledge_base_id: int
    description: str = ""


class EvalCandidateGenerateIn(BaseModel):
    limit: int = Field(default=10, ge=1, le=50)


class EvalQuestionCreate(BaseModel):
    dataset_id: int
    question: str
    reference_answer: str = ""
    source_doc_ids: list[str] = []
    question_type: str = "fact"


class EvalQuestionUpdate(BaseModel):
    question: str | None = None
    reference_answer: str | None = None
    source_doc_ids: list[str] | None = None
    question_type: str | None = None


class EvalRunCreate(BaseModel):
    dataset_id: int
    modes: list[str] = ["mini", "light", "naive"]
    top_k: int = Field(default=5, ge=1, le=20)
    judge_sample_rate: float = Field(default=1, ge=0, le=1)
