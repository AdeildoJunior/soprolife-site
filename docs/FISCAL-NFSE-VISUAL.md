# FISCAL-NFSE-VISUAL — 04/12/2026

**Entrega.** O botão **Visualizar nota** abre uma prévia HTML responsiva para NFS-e com XML arquivado. A tela identifica a visualização como informativa e exibe número, emissão, competência, prestador, tomador, serviço, valores, tributos, situação fiscal, chave e QR para a consulta oficial. Observações do portal aparecem separadas da situação confirmada. **Ver XML** e **Baixar XML** continuam disponíveis separadamente.

**Guarda e acesso.** A API valida o SHA-256, a chave e o ambiente do XML e gera os campos e o QR sob demanda. Gestor/admin conserva o acesso conforme RBAC. A resposta usa `private, no-store`, mascara CPF e omite os dados de contato. O HTML e o QR ficam em memória. A auditoria registra apenas o tipo do artefato e seu hash, além dos metadados normais da trilha. O HOTFIX-413 e o bloqueio do DANFSe local foram preservados.

**Validação.** Passaram 94 testes fiscais e de migração, 63 testes do proxy e o quality gate. Chromium e Firefox com dados sintéticos passaram em 1440, 768, 360 e 320 px e zoom de 200%. Foram conferidos teclado, foco, estados de carga e erro, sessão encerrada, permissões, textos longos e conteúdo do XML exibido como texto. O QR foi decodificado a partir das capturas em desktop e celular nos dois navegadores.

**Publicação.** Implementação local sobre `a94db0b`. Sem migração, dependência nova, push ou deploy.
