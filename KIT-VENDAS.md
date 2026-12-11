# Kit de vendas — Agenda WhatsApp

Objetivo: fechar os 3 primeiros clientes fundadores sem construir mais nada.
Preço de fundador (já sugerido): **R$ 697 setup + R$ 147/mês**.
Meta de caixa se fechar 3: **R$ 2.091 de entrada + R$ 441/mês recorrente**.
Com 10 clientes: R$ 1.470/mês recorrentes numa VPS que você já paga.

## A conta que vende (use na conversa)

> "Quanto custa uma falta pra você? Se o horário vale R$ 50 e você tem
> 2 faltas por semana, são ~R$ 400/mês jogados fora. O sistema custa
> R$ 147/mês. Se ele evitar 3 faltas no mês, já se pagou — o resto é lucro."

Ajuste o ticket ao nicho: clínica/estética (R$ 150–300/sessão) se paga
evitando **1 falta/mês**. Barbearia (R$ 40–60) precisa evitar ~3.

## Quem prospectar primeiro (nesta ordem)

1. Quem você já conhece ou já é cliente — abordagem quente converte 10x mais.
2. Barbearia, estética, clínica, pet shop com Instagram ativo e link na bio
   fraco (só WhatsApp manual ou Linktree) — sinal de que agenda na mão.
3. Negócio com boas avaliações no Google e movimento visível: tem demanda,
   logo tem falta.

Evite: quem já usa sistema de agendamento conhecido (pergunte antes) e
quem atende só por ordem de chegada.

## Abordagem (manual, um a um — nunca disparo em massa)

### Instagram DM / WhatsApp pessoal
> Oi, [nome], tudo bem? Vi que vocês agendam pelo WhatsApp aqui no perfil.
> Montei um sisteminha que confirma o horário e manda lembrete automático
> 24h e 2h antes pro cliente — é pra reduzir falta. Posso te mostrar em
> 3 minutos como ficaria com o nome da [negócio]? Sem compromisso.

### Presencial (melhor conversão)
> "Oi, sou o Ricardo, trabalho com automação pra negócio local. Posso te
> fazer uma pergunta rápida? Vocês perdem muito horário com cliente que
> marca e não aparece?" *(deixe responder)* "Montei um sistema que confirma
> e lembra o cliente no WhatsApp sozinho. Te mostro no meu celular em
> 3 minutos?"

### Follow-up (se não responder)
- **D+1:** "Oi, [nome], só pra não ficar perdido aqui em cima 🙂 Quer que eu
  te mande um vídeo de 1 minuto mostrando como funciona?"
- **D+3:** "Última vez que te chamo sobre isso, prometo. Estou fechando
  3 vagas de fundador com desconto no setup essa semana. Se fizer sentido,
  te mostro; se não, sem problema nenhum."
- Depois do D+3: pare. Anote na planilha e revisite em 30 dias.

## Demo de 3 minutos (roteiro)

1. **(30s) A página:** abra a demo já com o nome do negócio dele
   (`BUSINESS_NAME` trocado) e mostre o cliente escolhendo serviço e horário.
2. **(60s) A mágica:** faça um agendamento com o número **dele** na frente
   dele. O WhatsApp de confirmação chega na hora pedindo 1 ou 2.
   Peça pra ele responder **1** e mostre o painel atualizando sozinho.
3. **(30s) Os lembretes:** "24h e 2h antes ele recebe de novo, sem você
   fazer nada. Se responder 2, o horário libera pra outro cliente."
4. **(30s) O painel:** agenda do dia, faltas, e o botão de concluir que
   pede avaliação no Google.
5. **(30s) Fechamento:** "Pra fundador eu faço R$ 697 pra instalar e
   configurar tudo, e R$ 147/mês com hospedagem e suporte. Deixo rodando
   em 48h. Quer que eu já deixe a sua instância pronta?"

## Objeções prováveis

- **"Já agendo pelo WhatsApp mesmo."** → "E funciona — o problema é o seu
  tempo e a falta. Isso aqui não troca seu WhatsApp: ele confirma e lembra
  sozinho, você só olha a agenda pronta."
- **"Tá caro."** → Volte à conta: "Quantas faltas por mês você acha que tem?
  Se forem mais de 3, o sistema se paga e ainda sobra. O setup é uma vez só."
- **"Meu cliente é mais velho, não usa site."** → "Ele não precisa baixar
  nada: recebe no WhatsApp que já usa e responde 1 ou 2. E você pode lançar
  o agendamento manual no painel pra quem ligar."
- **"E se banirem meu número?"** → Seja honesto: "A gente só manda pra quem
  agendou e autorizou — confirmação e 2 lembretes, nada de disparo pra
  lista. É o uso mais seguro possível. Se um dia quiser, migro pra API
  oficial do WhatsApp."
- **"Vou pensar."** → "Claro. Só te peço uma coisa: anota quantas faltas
  você tiver essa semana. A gente se fala [dia] e faz a conta juntos, pode ser?"
  *(marque o dia na planilha e cumpra)*

## Plano de 7 dias

| Dia | O que fazer |
|---|---|
| 1 (hoje/amanhã) | Subir a demo no Coolify com um nome fictício de barbearia, testar agendamento + confirmação no seu número |
| 2 | Listar 50 negócios na planilha `prospeccao.csv` (Google Maps + Instagram da sua cidade) |
| 3–5 | Abordar 10–15/dia (presencial de manhã/tarde, DM no fim do dia), demo pra quem aceitar |
| 6 | Follow-up D+1/D+3 de quem não respondeu; fechar fundadores |
| 7 | Instalar o primeiro cliente (checklist abaixo) e pedir indicação + depoimento |

## Checklist de instalação por cliente (48h)

- [ ] Novo recurso no Coolify a partir do mesmo repo (Dockerfile, porta 8000)
- [ ] Volume persistente em `/data`
- [ ] Variáveis: `BUSINESS_NAME` do cliente, `ADMIN_PASSWORD` e `SECRET_KEY`
      **novas e únicas**, `WEBHOOK_SECRET` novo, horários (`OPEN_HOUR`,
      `CLOSE_HOUR`, `WORK_DAYS`), `GOOGLE_REVIEW_URL` do cliente
- [ ] Instância própria na Evolution com o número do cliente conectado
      (QR code com ele presente) — nunca compartilhe instância entre clientes
- [ ] Webhook da instância → `https://dominio-do-cliente/webhook/evolution?secret=...`
      (evento `messages.upsert`)
- [ ] Cadastrar serviços reais no `/admin` e apagar os de exemplo
- [ ] Agendamento de teste com o número do dono: confirmar com "1", conferir painel
- [ ] Entregar: link da página (pra bio do Instagram), senha do painel,
      explicação de 5 minutos e combinado de suporte
- [ ] Cobrança: setup na instalação, mensalidade com vencimento fixo (Pix recorrente/boleto)
- [ ] Backup do volume `/data` na rotina da VPS

## Regras pra não queimar o negócio

- Nada de disparo em massa nem lista fria pela Evolution — só confirmação e
  lembrete pra quem agendou e autorizou (o sistema já faz opt-out com `SAIR`).
- Uma instância e um número por cliente; se um número cair, não derruba os outros.
- Não prometa "zero faltas": prometa confirmação e lembrete automáticos e
  horário liberado quando o cliente cancela.
