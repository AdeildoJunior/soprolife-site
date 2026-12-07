# Guia rápido: experimentar o atendimento e o copiloto (demo sintética)

Tudo é fictício. Nada sai para a Meta, a Anthropic ou o Pix real.

## 1. Subir a demo
No computador:
```bash
M15_TEST_PYTHON=/home/fedorasurf/soprolife-site/painel-soprolife/nucleo-m15/.venv/bin/python \
  bash /home/fedorasurf/soprolife-worktrees/soprana-pilot-final-01/painel-soprolife/scripts/connect-unified-demo.sh
```
A senha aparece no fim (`cat <pasta>/senha-demo.txt`). No celular (tailnet):
`bash painel-soprolife/scripts/connect-demo-mobile.sh start` e abrir a URL que ele imprime.

## 2. Ser o cliente
- **Chat do site:** depois de entrar no painel, abra `/painel-soprolife/connect-chat-demo.html`
  (outra aba ou o celular), escolha a marca e escreva, por exemplo: "Qual o preparo para a espirometria?".
- **Instagram:** como admin, `POST /api/v1/connect/sim/instagram/17840000000000101/fixture`
  `{"text": "Vocês atendem sábado?", "contact": "0042"}` (o painel recebe pelo caminho oficial).
- **WhatsApp:** as conversas simuladas já vêm semeadas.

## 3. Ser o atendente
1. Entre como `operacional@connect.local` → **Connect**: a conversa nova aparece com a marca,
   a intenção e o rascunho da Soprana (base aprovada).
2. **Assumir** → revisar → **Enviar**. A resposta só sai com sua confirmação; no chat do site ela
   aparece no widget em até 4 s.
3. Pergunta clínica ("meu resultado deu 70%, é grave?") vai direto para a fila humana.
4. "parar" bloqueia o contato.

## 4. Copiloto e IA
- **Soprana Intelligence › Copiloto:** pergunte "o que está pendente hoje?" (intérprete simulado).
- **Saúde operacional › Integrações:** estado de cada canal, pendências, orçamento e **Pausar IA agora**
  (com a IA pausada, as respostas usam só o texto literal publicado).

## 5. Privacidade
**Central de Privacidade › Decisões institucionais:** preencha e **salve o rascunho** (não vale);
a aprovação exige nome e referência de quem aprova.

## Encerrar
Ctrl-C no terminal da demo (o banco efêmero é apagado). No celular: `connect-demo-mobile.sh stop`.
