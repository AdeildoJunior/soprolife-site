"""Laboratório local da Soprana, isolado do painel e da API principal."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
from threading import RLock
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import Person, SopranaArticle, SopranaArticleVersion, User
from ...security import ROLE_GESTOR, ROLE_MEDICO, get_role, user_effective_roles
from .. import build_simulation
from ..autonomy import FIXED, LOCAL, SERVICE_BODIES, Policy, Rule, get_policy, set_policy
from ..channel_controls import ChannelControls
from ..contracts import Channel, ChannelAccount, ConversationState
from ..crypto import ContentCipher
from ..directory import FixtureDirectory
from ..engine import ConnectEngine, serialize
from ..intelligence import Brain, IntelError
from ..learning import PublishedKnowledge
from ..store import SqlStore

CORE = Path(__file__).resolve().parents[3]
FIXTURE = CORE / "fixtures/connect/soprana-homologation.json"
TENANTS = ("soprolife", "eeglife")
START = datetime(2026, 1, 5, 15, tzinfo=timezone.utc)  # segunda-feira sintética
MAX_CONVERSATIONS = 64
MAX_ACTIONS = 60
ARTICLE_TITLES = {"saudacao": "Saudação", "identificacao": "Identificação", "comercial": "Comercial",
                  "transferencia": "Transferência", "fora_expediente": "Fora do expediente"}


@dataclass
class LabClock:
    at: datetime

    def __call__(self):
        return self.at


@dataclass
class Conversation:
    tenant: str
    channel: Channel
    account: str
    sender: str
    directory: FixtureDirectory
    clock: LabClock
    engine: ConnectEngine
    id: str | None = None
    actions: int = 0


class Lab:
    def __init__(self, database):
        url = database.url
        if (url.get_backend_name() != "postgresql" or url.host != "127.0.0.1"
                or not (url.database or "").startswith("soprana_homolog_")):
            raise ValueError("lab_requires_disposable_loopback_postgres")
        self.database = database
        self.secret, self.identity_key = secrets.token_bytes(32), secrets.token_bytes(32)
        self.cipher = ContentCipher({"v1": secrets.token_bytes(32)}, "v1")
        self.quota = ChannelControls(database, self.identity_key)
        self.lock = RLock()
        self.conversations: dict[str, Conversation] = {}
        self.catalog = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self._seed()

    def _seed(self):
        with Session(self.database) as db, db.begin():
            if db.scalar(select(User.id).limit(1)) is not None:
                raise ValueError("lab_requires_empty_database")
            author = User(email="autor@soprana.test", nome="Autor sintético", password_hash="!")
            reviewer = User(email="revisao@soprana.test", nome="Revisão sintética", password_hash="!",
                            roles=[get_role(db, ROLE_MEDICO)])
            operator = User(email="equipe@soprana.test", nome="Equipe sintética", password_hash="!",
                            roles=[get_role(db, ROLE_GESTOR)])
            people = [Person(public_code=f"LABSOPRANA{i}", nome_completo=f"Pessoa sintética {i}",
                             nome_normalizado=f"pessoa sintetica {i}") for i in (1, 2)]
            db.add_all([author, reviewer, operator, *people])
            db.flush()
            self.reviewer, self.operator = reviewer.id, operator.id
            self.shared_ids = [p.id for p in people]
            brain = Brain(db, clock=lambda: START)
            for tenant in TENANTS:
                spec = self.catalog[tenant]
                if spec["body"] not in SERVICE_BODIES[tenant]:
                    raise ValueError("lab_catalog_outside_services_allowlist")
                brain.create(tenant, "servicos", "lab-servicos", {
                    "title": "Serviços da marca", "body": spec["body"], "source": spec["source"]}, author.id)
                for intent, body in FIXED.items():
                    brain.create(tenant, "faq", "lab-" + intent.replace("_", "-"), {
                        "title": ARTICLE_TITLES[intent],
                        "body": body, "source": "Modelos de atendimento da Soprana"}, author.id)
                rules = {intent: Rule(mode="automatico_restrito", article="lab-" + intent.replace("_", "-"))
                         for intent in (*FIXED, "servicos")}
                rules["urgencia"] = Rule(mode="automatico_restrito")
                schedule = {"seg": [{"opens": "09:00", "closes": "17:00"}]}
                policy = Policy.model_validate({"paused": False, "schedule": schedule,
                                                "rules": rules, "max_per_minute": 20})
                for channel in Channel:
                    set_policy(db, tenant, channel.value, policy, None)

    def knowledge(self, tenant):
        with Session(self.database) as db:
            rows = db.execute(
                select(SopranaArticle, SopranaArticleVersion).join(
                    SopranaArticleVersion, (SopranaArticleVersion.article_id == SopranaArticle.id)
                    & (SopranaArticleVersion.tenant == SopranaArticle.tenant))
                .where(SopranaArticle.tenant == tenant).order_by(SopranaArticle.slug)
            ).all()
            return {
                "articles": [{"id": version.id, "title": version.title, "body": version.body,
                              "state": version.state, "source": version.source,
                              "references": self.catalog[tenant]["references"] if article.category == "servicos"
                              else ["docs/CONNECT_SOPRANA_AUTONOMY.md"]}
                             for article, version in rows],
                "pending": self.catalog[tenant]["pending"],
            }

    def review(self, tenant, version_id):
        with Session(self.database) as db, db.begin():
            reviewer = db.get(User, self.reviewer)
            brain = Brain(db, clock=lambda: START)
            brain.approve(tenant, version_id, reviewer.id, user_effective_roles(reviewer))
            brain.publish(tenant, version_id, self.operator)
        return self.knowledge(tenant)

    def new(self, tenant, channel, outside, ambiguous):
        with self.lock:
            number = len(self.conversations) + 1
            if number > MAX_CONVERSATIONS:
                raise IntelError("limite_de_conversas", 409)
            channel = Channel(channel)
            account = f"homolog-{tenant}-{channel.value}"
            prefix = {Channel.WHATSAPP: "55210000", Channel.INSTAGRAM: "sim-ig-",
                      Channel.WEBCHAT: "sim-web-"}[channel]
            sender = f"{prefix}{number:04}"
            directory = FixtureDirectory({tenant: {sender: self.shared_ids}} if ambiguous else {})
            clock = LabClock(START + timedelta(hours=7) if outside else START)
            template = build_simulation(self.secret, self.identity_key, clock=clock)
            template.accounts[(channel.value, account)] = ChannelAccount(tenant, channel, account, "simulated")
            template.autonomy = self.quota
            token = uuid4().hex
            self.conversations[token] = Conversation(tenant, channel, account, sender, directory, clock, template)
            with Session(self.database) as db:
                return {"id": token, **self._view(db, self.conversations[token])}

    def _view(self, db, chat, engine=None):
        _, policy = get_policy(db, chat.tenant, chat.channel.value)
        view = {"tenant": chat.tenant, "channel": chat.channel.value, "time": chat.clock().astimezone(LOCAL).isoformat(),
                "open": policy.during_hours(chat.clock()), "state": "new", "messages": []}
        if chat.id:
            c = engine.get(chat.tenant, chat.id)
            data = serialize(c, detail=True)
            # O laboratório mostra o agregado, sem IDs de remetente, conta ou usuários.
            view.update(state=data["state"], priority=data["priority"], handoff=data["handoff_reason"],
                        identity=data["identity"], messages=[
                            {"direction": m["direction"], "origin": m["origin"], "text": m["text"],
                             "state": m["delivery"]["state"] if m["delivery"] else None} for m in data["messages"]])
        return view

    def turn(self, token, action, message, seconds):
        with self.lock, Session(self.database) as db:
            chat = self.conversations.get(token)
            if chat is None:
                raise IntelError("conversa_nao_encontrada", 404)
            if chat.actions >= MAX_ACTIONS:
                raise IntelError("limite_de_interacoes", 409)
            if action != "patient" and chat.id is None:
                raise IntelError("aguarde_primeira_mensagem", 409)
            chat.actions += 1
            # Mantém a ordem natural do histórico mesmo em turnos sem avanço manual.
            chat.clock.at += timedelta(seconds=max(2, seconds))
            engine = chat.engine.with_store(SqlStore(db, self.cipher)).with_knowledge(
                PublishedKnowledge(db, clock=chat.clock))
            if action == "patient":
                event = {"id": uuid4().hex, "from": chat.sender, "type": "text", "text": message,
                         "timestamp": int(chat.clock().timestamp()) - 1}
                body = json.dumps({"object": "connect.sim.v1", "account_id": chat.account, "events": [event]}).encode()
                adapter = engine.adapters["simulated"]
                result = engine.receive(chat.channel.value, chat.account, body,
                                        {"X-Connect-Signature": adapter.sign(body)}, chat.directory)
                chat.id, = result["conversations"]
                c = engine.get(chat.tenant, chat.id)
                for d in c.deliveries:
                    if d.next_attempt_at is not None and d.next_attempt_at <= chat.clock():
                        engine.dispatch(chat.tenant, chat.id, d.id, chat.directory)
            elif action == "assign":
                engine.assign(chat.tenant, chat.id, self.operator)
            elif action == "operator":
                engine.reply(chat.tenant, chat.id, message, self.operator, chat.directory, reply_key=uuid4())
            else:
                if engine.get(chat.tenant, chat.id).state is not ConversationState.HUMAN_ACTIVE:
                    raise IntelError("equipe_deve_assumir", 409)
                engine.resolve(chat.tenant, chat.id, self.operator)
            return self._view(db, chat, engine)
