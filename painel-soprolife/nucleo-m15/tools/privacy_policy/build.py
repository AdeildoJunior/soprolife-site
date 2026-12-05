import os
import json, sys, html
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from policy_text import sections, RAZAO, CNPJ, WHATS, EMAIL, UPDATED
import os
ROOT = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(ROOT, "..", "..", "fixtures", "connect", "privacy-policies.json")
from policy_text import VERSION
d = json.load(open(FIX))
short = {
 "soprolife": ["Quem trata: " + RAZAO + ", CNPJ " + CNPJ + ".",
   "Usamos seus dados para atender, agendar, realizar o exame e entregar o laudo (tutela da saúde).",
   "Lembretes e novidades só com sua autorização; não usamos conversas para treinar IA.",
   "Compartilhamos só com médicos, unidade parceira, Meta (WhatsApp/Instagram) e hospedagem.",
   "Direitos: escreva PRIVACIDADE, SAIR ou ATENDENTE; ou " + EMAIL + "."],
}
short["eeglife"] = list(short["soprolife"])
for p in d["policies"]:
    t = p["tenant"]
    secs = sections(t)
    p["version"] = VERSION
    p["status"] = "rascunho"
    p["summary"] = [
        "Usamos seu nome, telefone e o que você enviar para agendar, orientar o preparo e realizar seu exame.",
        "Dados de saúde são sensíveis: só a equipe do seu atendimento tem acesso; não vendemos nem cedemos seus dados.",
        "Esta é uma assistente automática: não faz diagnóstico nem prescrição. Peça uma pessoa quando quiser.",
        "Lembretes só se você autorizar. Não usamos suas conversas para treinar inteligência artificial.",
    ]
    p["short_text"] = short[t]
    p["full_text"] = [f"{title}. " + " ".join(paras) for _, title, paras in secs]
    p["policy_url"] = None
    p["draft_url"] = ("https://soprolife.com.br/politica-de-privacidade/" if t == "soprolife"
                      else "https://eeglife.com.br/politica-de-privacidade/")
    p["sources"] = ["eeglife-site/site.config.json (operadora/contato, conferido 18/10/2026)",
                    "soprolife-site main: rodapé e JSON-LD (e-mail, WhatsApp), assets/analytics.js (GA4 com consentimento)",
                    "docs/SOPROLIFE_MASTER_CONTEXT.md (Hostinger, GitHub Pages, Tailscale, NFS-e)"]
d["_aviso"] = ("RASCUNHO para revisão jurídica (CONNECT-PRIVACY-02). Dados institucionais de fontes oficiais do "
               "repositório; itens [a confirmar] pendentes. Ativação real exige status=aprovada, revisor e URL publicada.")
open(FIX, "w").write(json.dumps(d, ensure_ascii=False, indent=2) + "\n")

# ---- página SoproLife
secs = sections("soprolife")
toc = "\n".join(f'          <li><a href="#{k}">{html.escape(t)}</a></li>' for k, t, _ in secs)
body = "\n".join(
    f'      <section class="pp-sec" id="{k}">\n        <h2>{html.escape(t)}</h2>\n'
    + ('        <p><button type="button" class="pp-btn" data-cookie-prefs>Preferências de cookies</button></p>\n' if k == "cookies" else "")
    + "\n".join(f"        <p>{html.escape(x)}</p>" for x in paras) + "\n      </section>" for k, t, paras in secs)
page = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Política de privacidade | SoproLife</title>
  <meta name="description" content="Como a SoproLife trata seus dados pessoais e de saúde no atendimento, no WhatsApp, no Instagram e no site, conforme a LGPD.">
  <meta name="robots" content="noindex">
  <link rel="canonical" href="https://soprolife.com.br/politica-de-privacidade/">
  <link rel="icon" href="/favicon.ico">
  <style>
    :root {{ --ink:#12263a; --muted:#51627a; --line:#e2e8f0; --brand:#0f766e; --bg:#f7fafc; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font:16px/1.65 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; color:var(--ink); background:var(--bg); }}
    a {{ color:var(--brand); }}
    .pp-top {{ background:#fff; border-bottom:1px solid var(--line); }}
    .pp-top .in {{ max-width:880px; margin:0 auto; padding:12px 20px; display:flex; align-items:center; justify-content:space-between; gap:12px; }}
    .pp-top img {{ height:44px; width:auto; }}
    main {{ max-width:880px; margin:0 auto; padding:28px 20px 56px; }}
    h1 {{ font-size:clamp(1.6rem,4vw,2.2rem); margin:0 0 6px; line-height:1.2; }}
    .pp-meta {{ color:var(--muted); font-size:.92rem; margin:0 0 20px; }}
    .pp-draft {{ background:#fff7e0; border:1px solid #f1d28a; border-radius:10px; padding:10px 14px; font-size:.9rem; margin:0 0 20px; }}
    .pp-toc {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 18px; margin:0 0 24px; }}
    .pp-toc ol {{ margin:6px 0 0; padding-left:20px; columns:2 240px; }}
    .pp-sec {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:16px 20px; margin:0 0 14px; scroll-margin-top:16px; }}
    .pp-sec h2 {{ font-size:1.15rem; margin:0 0 8px; }}
    .pp-sec p {{ margin:0 0 10px; }}
    .pp-btn {{ font:inherit; font-weight:600; border:1px solid var(--brand); color:var(--brand); background:#fff; border-radius:999px; padding:8px 16px; min-height:40px; cursor:pointer; }}
    footer {{ text-align:center; color:var(--muted); font-size:.85rem; padding:24px 20px 40px; }}
    @media (max-width:560px) {{ body {{ font-size:15px; }} .pp-sec {{ padding:14px 16px; }} }}
  </style>
</head>
<body>
  <header class="pp-top"><div class="in"><a href="/" aria-label="SoproLife — início"><img src="/img/logo-tight.png" alt="SoproLife" width="150" height="70"></a><a href="/">Voltar ao site</a></div></header>
  <main>
    <h1>Política de privacidade</h1>
    <p class="pp-meta">Versão {VERSION} · atualizada em {UPDATED} · {html.escape(RAZAO)}, CNPJ {CNPJ}</p>
    <p class="pp-draft"><strong>Rascunho para revisão jurídica — não publicado.</strong> Itens marcados “[a confirmar]” dependem de decisão da empresa.</p>
    <nav class="pp-toc" aria-label="Sumário"><strong>Sumário</strong>
        <ol>
{toc}
        </ol>
    </nav>
{body}
  </main>
  <footer>{html.escape(RAZAO)} · CNPJ {CNPJ} · {EMAIL} · WhatsApp {WHATS}</footer>
  <script src="/assets/analytics.js" defer></script>
</body>
</html>
"""
out = os.environ["SOPROLIFE_SITE_DIR"] + "/politica-de-privacidade/index.html"
import os; os.makedirs(os.path.dirname(out), exist_ok=True)
open(out, "w").write(page)
print("ok", len(page))
