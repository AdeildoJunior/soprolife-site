"""Fonte única dos rascunhos de política (CONNECT-PRIVACY-02). Dados institucionais só de fontes
oficiais do repositório (site.config.json da EEGLife conferido em 18/10/2026; rodapé/JSON-LD do site
SoproLife). O que não tem evidência fica marcado [a confirmar]."""
RAZAO = "Sopro Life Diagnósticos e Soluções em Saúde LTDA"
CNPJ = "63.544.026/0001-10"
WHATS = "(21) 99890-1775"
EMAIL = "contato@soprolife.com.br"
UPDATED = "4 de dezembro de 2026"
VERSION = "2026-12-04.rascunho-3"

def sections(brand):
    eeg = brand == "eeglife"
    marca = "EEGLife" if eeg else "SoproLife"
    exame = "eletroencefalograma (EEG)" if eeg else "espirometria e consultas respiratórias"
    assistente = "assistente EEGLife" if eeg else "Soprana"
    site = "eeglife.com.br" if eeg else "soprolife.com.br"
    nav = ("Este site é estático: não usa cookies, analytics, pixels nem formulários. Se um chat de "
           "atendimento for instalado nele, este item será atualizado antes da ativação."
           if eeg else
           "Usamos Google Analytics 4 SOMENTE se você clicar em “Aceitar” no aviso de cookies; antes disso "
           "nenhuma ferramenta externa é carregada. Enviamos só visualizações de página e eventos genéricos "
           "(por exemplo, clique em “agendar”), sem nome, telefone ou dados de saúde. Você pode recusar ou "
           "mudar a escolha a qualquer momento pelo link “Preferências de cookies” no rodapé de cada página; ao "
           "recusar, apagamos os cookies de análise já gravados. Não usamos pixel de anúncios.")
    return [
        ("controlador", "Quem trata seus dados",
         [f"A marca {marca} é operada por {RAZAO}, CNPJ {CNPJ}, com sede no Rio de Janeiro/RJ, "
          "controladora dos dados pessoais tratados no seu atendimento.",
          f"Contato para assuntos de privacidade: {EMAIL} ou WhatsApp {WHATS} (escreva PRIVACIDADE). "
          "Encarregado (art. 41 da LGPD): [a confirmar — avaliação jurídica sobre a dispensa para agente de "
          "pequeno porte que trata dado sensível]."]),
        ("dados", "Quais dados tratamos",
         ["Identificação e contato: nome, telefone/WhatsApp, e-mail quando informado, data de nascimento "
          "e CPF quando necessários ao atendimento ou à nota fiscal.",
          f"Dados de saúde (sensíveis): pedido médico, informações clínicas necessárias ao {exame}, "
          "o registro do exame e o laudo.",
          "Conversas nos canais de atendimento (WhatsApp, Instagram Direct e chat do site, quando "
          "disponível): o conteúdo fica cifrado e é eliminado no prazo de retenção do canal.",
          "Portal de resultados e verificação de laudo: o código de acesso e os dados que você digita servem só "
          "para localizar e entregar o seu laudo; o portal não usa cookies de análise.",
          "Dados de navegação: ver “Cookies e navegação”."]),
        ("finalidades", "Para que usamos e com que base legal",
         [f"Atender, agendar, orientar o preparo, realizar o exame e entregar o laudo — tutela da saúde "
          "(art. 11, II, “f”) e execução de contrato (art. 7º, V). Não depende do seu aceite.",
          "Emitir nota fiscal e guardar documentação clínica — obrigação legal ou regulatória (art. 7º, II e "
          "art. 11, II, “a”).",
          "Lembretes do exame, do preparo e do retorno — consentimento específico, pedido no primeiro "
          "atendimento e revogável a qualquer momento.",
          "Novidades e campanhas — consentimento separado, oferecido só depois de confirmarmos sua "
          "identidade e nunca para menores de idade.",
          "Uso de conversas para treinar ou avaliar inteligência artificial — NÃO fazemos. Essa opção está "
          "desabilitada; se um dia for proposta, será pedida à parte e nunca vale para menores."]),
        ("assistente", "Atendimento automático",
         [f"A {assistente} é uma assistente automática que responde perguntas operacionais (horários, "
          "preparo, endereços, valores) com textos aprovados pela equipe. Ela não faz diagnóstico, não "
          "prescreve e transfere para uma pessoa em qualquer assunto clínico, urgência ou quando você pedir.",
          "No primeiro contato apresentamos este resumo com botões: “Concordo e sigo”, “Ver política” e "
          "“Não concordo”. Se não concordar, a automação fica desligada e uma pessoa continua o atendimento.",
          "Em caso de urgência, ligue 192 (SAMU). A orientação de urgência e o atendimento humano nunca "
          "dependem de aceite."]),
        ("compartilhamento", "Com quem compartilhamos",
         ["Médico solicitante e médico responsável pelo laudo (que pode ser externo à equipe).",
          "Estabelecimento parceiro onde o exame for realizado, no necessário ao atendimento.",
          "Meta Platforms (WhatsApp e Instagram), quando você escolhe esses canais — a mensagem também "
          "segue a política da própria plataforma.",
          "Hostinger (servidor onde ficam o sistema de atendimento e o banco de dados) e GitHub (hospedagem "
          f"das páginas públicas de {site}, sem dados de pacientes)."
          + ("" if eeg else " Google, para estatísticas do site apenas com seu consentimento."),
          "Tailscale (rede privada usada só pela equipe para acessar o servidor; não recebe dados de exames).",
          "Serviço de assinatura digital ICP-Brasil usado pelo médico para assinar laudos [a confirmar o "
          "fornecedor].",
          "Administração tributária municipal/nacional, para emissão de NFS-e; autoridades públicas mediante "
          "determinação legal.",
          "Não vendemos, alugamos nem cedemos seus dados."]),
        ("internacional", "Transferência internacional",
         ["Alguns fornecedores (Meta, Google, GitHub e Tailscale) processam dados também fora do Brasil. Essas "
          "transferências se apoiam nas hipóteses do art. 33 da LGPD — entre elas o cumprimento de contrato a "
          "pedido do titular e as cláusulas contratuais dos fornecedores [a confirmar pelo jurídico a hipótese "
          "aplicável a cada um]."]),
        ("cookies", "Cookies e navegação", [nav]),
        ("menores", "Crianças e adolescentes",
         ["O atendimento de menores ocorre no melhor interesse do paciente, com o responsável legal. "
          "Identificamos menores pela ficha (data de nascimento ou vínculo com o responsável). Para menores "
          "não oferecemos campanhas nem uso de conversas para IA."]),
        ("compartilhado", "Telefone compartilhado",
         ["Quando mais de uma pessoa usa o mesmo número, as escolhas valem para quem está conversando. "
          "Novidades e campanhas só são oferecidas depois de uma pessoa da equipe confirmar quem é o titular, "
          "e escolhas não passam automaticamente para outro cadastro."]),
        ("guarda", "Por quanto tempo guardamos",
         ["Documentação clínica: pelo prazo mínimo das normas do Conselho Federal de Medicina e da legislação.",
          "Conversas no sistema de atendimento: o conteúdo é cifrado e eliminado em até 24 horas (configuração "
          "atual) e os registros técnicos sem conteúdo (data, canal, situação) em até 30 dias. Cópias mantidas "
          "pela própria plataforma (WhatsApp/Instagram) seguem a política da Meta.",
          "Registro de consentimentos e revogações: mantido para comprovar suas escolhas (art. 8º, § 2º), "
          "sem telefone, nome ou conteúdo."]),
        ("seguranca", "Como protegemos",
         ["Acesso restrito por perfil, conteúdo das conversas cifrado, servidor acessível à equipe apenas "
          "por rede privada, registro de auditoria das ações e sigilo profissional.",
          "Em incidente com risco relevante, comunicaremos você e a ANPD (art. 48)."]),
        ("direitos", "Seus direitos",
         ["Confirmar e acessar, corrigir, anonimizar, bloquear ou eliminar, portabilidade, saber com quem "
          "compartilhamos, ser informado sobre não consentir e revogar o consentimento (art. 18).",
          f"No WhatsApp, Direct ou chat escreva PRIVACIDADE para ver e mudar suas escolhas, SAIR para parar "
          f"lembretes e novidades, ATENDENTE para falar com uma pessoa. Também por {EMAIL}. Podemos pedir "
          "confirmação de identidade. Você pode peticionar à ANPD."]),
        ("alteracoes", "Alterações",
         ["Cada versão tem número e data. Mudanças relevantes são avisadas no próximo contato e, se mudarem "
          "uma finalidade que depende de consentimento, pediremos sua escolha de novo."]),
    ]
