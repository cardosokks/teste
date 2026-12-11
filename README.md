# Agenda WhatsApp — anti-falta para negócios locais

Sisteminha completo, sem dependências (só Python), pronto para o Coolify.
Usa a sua **Evolution API** que já está rodando.

## O que ele faz

- **Página pública de agendamento** (`/`): cliente escolhe serviço, dia e horário livre,
  informa nome + WhatsApp e autoriza os lembretes.
- **Confirmação automática no WhatsApp** ao reservar, pedindo resposta **1** (confirmar)
  ou **2** (cancelar).
- **Lembretes automáticos 24h e 2h antes** do horário (sem duplicar).
- **Webhook da Evolution**: resposta do cliente confirma/cancela sozinha;
  `SAIR` cancela os lembretes daquele número (opt-out).
- **Pedido de avaliação no Google** depois que você marca o atendimento como concluído
  (se `GOOGLE_REVIEW_URL` estiver preenchida).
- **Painel do dono** (`/admin`, com senha): agenda, estatísticas, confirmar/concluir/
  faltou/cancelar, agendamento manual, cadastro de serviços, teste de WhatsApp e
  log das mensagens enviadas.
- Anti dupla-reserva, limite de tentativas, sessão assinada e CSRF no painel.
- Sem Evolution configurada (ou com `DRY_RUN_WHATSAPP=true`), roda em **modo
  demonstração**: registra as mensagens no log sem enviar — ótimo para testar e vender.

## Subir no Coolify (recomendado: via Git)

1. Crie um repositório (pode ser privado) no GitHub/GitLab e suba estes arquivos.
2. No Coolify: **+ New Resource → Public/Private Repository**, aponte para o repo.
3. Build Pack: **Dockerfile**. Porta exposta: **8000**.
4. Em **Persistent Storage**, adicione um volume montado em **`/data`**
   (é onde fica o banco SQLite — sem isso, perde os agendamentos a cada deploy).
5. Em **Environment Variables**, copie as variáveis do `.env.example` e preencha:
   - `ADMIN_PASSWORD` e `SECRET_KEY`: obrigatórias, troque os valores de exemplo.
   - `EVOLUTION_API_URL`: URL da sua Evolution, sem barra no final.
   - `EVOLUTION_API_KEY`: apikey da instância (ou a global).
   - `EVOLUTION_INSTANCE`: nome exato da instância conectada.
   - `WEBHOOK_SECRET`: invente um segredo.
   - `BUSINESS_NAME`, horários e `GOOGLE_REVIEW_URL` a gosto.
6. Configure o domínio (ex.: `agenda.seudominio.com.br`) e faça **Deploy**.
7. Abra o domínio, faça um agendamento de teste com o seu número e confira no `/admin`.

### Alternativa: Docker Compose no Coolify

**+ New Resource → Docker Compose**, aponte para o mesmo repositório usando o
`docker-compose.yml` incluído (ele já cria o volume `agenda_data`). Preencha as
variáveis de ambiente do mesmo jeito e informe a porta **8000** no domínio.

## Configurar o webhook na Evolution API

Para o cliente confirmar/cancelar respondendo no WhatsApp, aponte o webhook da
instância para:

```
https://agenda.seudominio.com.br/webhook/evolution?secret=SEU_WEBHOOK_SECRET
```

Evento necessário: **MESSAGES_UPSERT** (na Evolution v2, `messages.upsert`).
Sem o webhook, o sistema ainda agenda e manda lembretes — só a resposta 1/2 não funciona.

## Testar localmente (sem Coolify)

```bash
cp .env.example .env   # ajuste os valores; DRY_RUN_WHATSAPP=true para não enviar
set -a; source .env; set +a
DATABASE_PATH=./app.db python3 app.py
# abra http://localhost:8000  (painel em /admin)
```

Ou com Docker: `docker compose up --build` (lê as variáveis do ambiente/`.env`).

## Como vender isso

- Uma instalação por cliente (um container + um volume por negócio no Coolify),
  trocando `BUSINESS_NAME`, serviços e a instância da Evolution de cada um.
- Preço de fundador sugerido: **R$ 697 de setup + R$ 147/mês**.
- Argumento: "se evitar 3 faltas por mês, já se pagou".
- Faça backup do volume `/data` (o banco é um único arquivo `app.db`).

## Avisos honestos

- A Evolution API via Baileys é **não-oficial**: existe risco de o número ser
  restringido/banido pelo WhatsApp, principalmente com envio em massa.
  Este sistema só manda mensagens para quem agendou e autorizou (confirmação,
  2 lembretes e avaliação) — mantenha assim, nada de disparo para lista fria.
- Para clientes maiores, considere migrar o envio para a API oficial do WhatsApp
  (a Evolution também suporta o canal oficial).
- Troque `ADMIN_PASSWORD`/`SECRET_KEY` e use HTTPS (o Coolify emite o certificado).
