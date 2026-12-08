"""Pydantic models shared across Curlix routers."""
import logging
from pydantic import BaseModel
from typing import Optional

logger = logging.getLogger(__name__)


class ProxyRequest(BaseModel):
    url: str
    method: str = "GET"
    headers: dict = {}
    cookies: dict = {}
    body: str = ""
    body_b64: Optional[str] = None  # base64-encoded raw bytes (file uploads / binary)
    use_proxy: bool = False
    proxy_url: Optional[str] = None
    proxy_user: Optional[str] = None
    proxy_pass: Optional[str] = None
    use_ntlm: bool = False
    ntlm_user: Optional[str] = None
    ntlm_pass: Optional[str] = None
    use_kerberos: bool = False
    kerberos_spn: Optional[str] = None


class AIFillRequest(BaseModel):
    description: str
    api_base: Optional[str] = None
    api_key: Optional[str] = None
    model: str = "gpt-4o-mini"
    call_ai: str = "responses"
    response_style: str = "strict_json"
    proxy_url: Optional[str] = None
    proxy_user: Optional[str] = None
    proxy_pass: Optional[str] = None
    api_version: str = None


class LoginRequest(BaseModel):
    username: str
    password: str


class UserRegisterRequest(BaseModel):
    username: str
    password: Optional[str] = None
    auth_key: Optional[str] = None
    env_salt: Optional[str] = None


class UserLoginRequest(BaseModel):
    username: str
    password: Optional[str] = None
    auth_key: Optional[str] = None


class UserChangePasswordRequest(BaseModel):
    old_auth_key: str
    new_auth_key: str
    new_env_salt: str
    vars: list = []


class RenameRequest(BaseModel):
    handle: str


class SwitchDeviceRequest(BaseModel):
    identity: str


class UserCreateRequest(BaseModel):
    username: str
    password: str
    role: str = "user"


class UserUpdateRequest(BaseModel):
    role: Optional[str] = None
    password: Optional[str] = None


class AdminUserUpdateRequest(BaseModel):
    role: str


class EnvVarsRequest(BaseModel):
    vars: list


class FlowRunRequest(BaseModel):
    graph: dict
    vars: dict = {}
    env_vars: dict = {}
    flow_id: Optional[int] = None
    flow_name: Optional[str] = None
    use_proxy: bool = False
    proxy_url: Optional[str] = None
    proxy_user: Optional[str] = None
    proxy_pass: Optional[str] = None
    use_ntlm: bool = False
    ntlm_user: Optional[str] = None
    ntlm_pass: Optional[str] = None
    use_kerberos: bool = False
    target_node_id: Optional[str] = None
    start_node_id: Optional[str] = None
    initial_cookies: Optional[dict] = None
    initial_headers: Optional[dict] = None
    initial_body: Optional[str] = None
    initial_status: Optional[int] = None
