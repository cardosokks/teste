# Agenda Barbearia — vitrine, agendamento e lembretes no WhatsApp

Sistema completo para barbearia, sem dependências (só Python), pronto para o Coolify.
Usa a sua **Evolution API** que já está rodando. Atualizar da v1 é só trocar os
arquivos e redeployar: o banco existente é migrado automaticamente, sem perder dados.

## O que ele faz

**Página pública (template barbearia, tema escuro/dourado)**
- Vitrine com serviços e preços, equipe de barbeiros, endereço, Instagram e horários
- Agendamento escolhendo **serviço + barbeiro** (ou "primeiro disponível"),
  com horários livres calculados por profissional
- Confirmação automática no WhatsApp (responder **1** confirma, **2** cancela, `SAIR` desliga lembretes)
- Lembretes automáticos **24h e 2h antes** e pedido de avaliação no Google após concluir

**Painel administrativo com login (`/admin`)**
- **Login de verdade**: usuários com senha protegida por hash (PBKDF2), sessão assinada,
  troca de senha e logout
- **Papéis**: administrador vê e gerencia tudo; cada barbeiro tem o próprio login
  e vê **só a agenda dele** (e só mexe nos horários dele)
- Dashboard: horários de hoje, confirmados, aguardando, **receita do mês** e faltas
- Agenda com filtros (data, status, barbeiro, busca por cliente/telefone)
- Agendamento manual, confirmar/concluir/faltou/cancelar
- Cadastro de **serviços** (com descrição, duração e preço) e de **barbeiros**
  (nome, especialidade e bio que aparecem na vitrine)
- **Bloqueios de horário** (folga de um barbeiro ou barbearia fechada)
- **Usuários do painel**: criar, desativar e redefinir senha
- Lista de **clientes** com visitas concluídas e último agendamento
- Teste de WhatsApp e log das mensagens enviadas

Sem Evolution configurada (ou com `DRY_RUN_WHATSAPP=true`), roda em **modo
demonstração**: registra as mensagens no log sem enviar — ótimo para testar e vender.

## Primeiro acesso

Na primeira subida, o sistema cria o administrador com `ADMIN_USERNAME` /
`ADMIN_PASSWORD` das variáveis de ambiente. Depois disso, usuários e senhas são
gerenciados dentro do painel — mudar `ADMIN_PASSWORD` no Coolify **não** altera a
senha de um usuário já criado (use "Minha senha" no painel ou redefina por outro admin).

## Subir no Coolify

1. Suba estes arquivos num repositório (pode ser privado).
2. No Coolify: **+ New Resource → repositório**, Build Pack **Docker Compose**
   (o `docker-compose.yml` já cria o volume do banco) ou **Dockerfile** com volume em `/data`.
3. Porta/domínio: serviço `agenda`, porta **8000**, com HTTPS.
4. Variáveis de ambiente: copie do `.env.example` — obrigatórias `ADMIN_PASSWORD`,
   `SECRET_KEY` e os dados da Evolution (`EVOLUTION_API_URL` com `https://`,
   `EVOLUTION_API_KEY`, `EVOLUTION_INSTANCE`, `WEBHOOK_SECRET`).
5. Deploy, abra o domínio, entre em `/admin`, ajuste serviços/barbeiros reais
   (os de exemplo são fictícios) e crie os logins da equipe.

## Webhook na Evolution API

Em **Events → Webhook** da instância:
- **Enabled**: ligado
- **URL**: `https://SEU-DOMINIO/webhook/evolution?secret=SEU_WEBHOOK_SECRET`
  (o mesmo valor da variável `WEBHOOK_SECRET` no Coolify)
- **Webhook by Events**: desligado · **Webhook Base64**: desligado
- Eventos: marcar **só `MESSAGES_UPSERT`**

Sem o webhook, o sistema agenda e manda lembretes — só a resposta 1/2 não funciona.

## Testar localmente

```bash
cp .env.example .env   # ajuste; DRY_RUN_WHATSAPP=true para não enviar
set -a; source .env; set +a
DATABASE_PATH=./app.db python3 app.py
# http://localhost:8000  ·  painel em /admin
```

## Como vender

- Uma instalação por barbearia (container + volume por cliente no Coolify),
  trocando nome, serviços, barbeiros e a instância da Evolution.
- Preço sugerido: **R$ 697 de setup + R$ 147/mês**. Argumento: "se evitar
  3 faltas por mês, já se pagou" — e o dono ainda ganha a página da barbearia.
- Backup: o banco é um único arquivo `app.db` no volume `/data`.

## Avisos honestos

- Evolution via Baileys é **não-oficial**: risco de restrição/banimento do número,
  principalmente com envio em massa. Este sistema só manda para quem agendou e
  autorizou — mantenha assim, nada de disparo para lista fria.
- Nunca cole apikey/senhas em chat ou print. Troque `ADMIN_PASSWORD`/`SECRET_KEY`
  de exemplo e use HTTPS.
