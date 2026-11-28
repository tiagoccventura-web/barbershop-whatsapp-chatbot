# AtendeZap AI

![CI](../../actions/workflows/ci.yml/badge.svg)

Chatbot de **agendamento para barbearias via WhatsApp**, construído em **FastAPI + PostgreSQL** sobre a **WhatsApp Cloud API oficial da Meta**.
O cliente conversa pelo WhatsApp, escolhe serviço, barbeiro, data e horário, e o agendamento é gravado no banco.

## O que ele faz

- Conversa guiada em 5 etapas (serviço → barbeiro → data → horário → confirmação), com entrada flexível: `14h`, `14:00`, `1400`, `"cabelo e barba"`, `"tanto faz"`...
- **Mostra só horários livres**, consultando o banco, e descarta horários que já passaram no dia de hoje.
- **"Sem preferência"** escolhe automaticamente o primeiro barbeiro livre no horário.
- Valida datas (formato, calendário, passado e limite de 60 dias).
- **Não mente quando o banco falha**: avisa o cliente e mantém a conversa para tentar de novo, em vez de confirmar um agendamento que não foi gravado.
- Trata o caso de dois clientes disputando o mesmo horário (reconfere antes de gravar).
- Webhook da Meta com **validação de assinatura (HMAC-SHA256)**, deduplicação de reenvios e processamento de várias mensagens por requisição.
- Sessões com expiração (30 min) e logs sem expor o número completo do cliente.
- Base pronta para o fluxo "Conectar WhatsApp" (Embedded Signup) do painel.

## Arquitetura

```mermaid
flowchart LR
    C[Cliente no WhatsApp] -->|mensagem| M[Meta Cloud API]
    M -->|POST /webhook + assinatura| A[FastAPI: main.py]
    A --> W[webhook_service.py]
    W --> F[barbershop_flow.py<br/>máquina de estados]
    F <-->|horários / agendamentos| P[(PostgreSQL)]
    W -->|resposta| K[meta_client.py]
    K -->|Graph API| M
```

| Arquivo | Responsabilidade |
|---|---|
| `main.py` | Rotas HTTP, CORS, verificação/assinatura do webhook |
| `webhook_service.py` | Lê o envelope da Meta, chama o bot, envia a resposta |
| `barbershop_flow.py` | Lógica da conversa e regras de disponibilidade (independente de HTTP) |
| `meta_client.py` | Cliente da Graph API (envio, status, Embedded Signup) |
| `security.py` | Assinatura do webhook e API key das rotas administrativas |
| `db.py` | Conexão com o PostgreSQL por variáveis de ambiente |
| `tests/` | 76 testes automatizados (pytest) |

## Como rodar

Requer Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # preencha com suas credenciais
uvicorn main:app --reload
```

O arquivo `.env` é carregado automaticamente. Documentação interativa em `http://localhost:8000/docs`.

Para conversar com o bot pelo navegador, sem WhatsApp, ligue `DEBUG_ROUTES=1` no `.env` (somente local) e acesse `/chat?message=oi`.

## Testes

```bash
pip install -r requirements-dev.txt
pytest
```

Os testes usam um banco falso em memória, então não precisam de PostgreSQL nem de credenciais da Meta. Cobrem o parser de horário e de serviço, o fluxo completo, disputa de horário, banco fora do ar, expiração de sessão, assinatura do webhook, payloads malformados e proteção das rotas administrativas. O GitHub Actions roda tudo a cada push.

## Endpoints

| Rota | Acesso | Descrição |
|---|---|---|
| `GET /health` | público | Servidor no ar |
| `GET /webhook` | Meta | Verificação do webhook (`META_VERIFY_TOKEN`) |
| `POST /webhook` | Meta | Recebe mensagens (assinatura validada com `META_APP_SECRET`) |
| `GET /whatsapp/connect/config` | público | `app_id` / `config_id` para o Embedded Signup |
| `POST /whatsapp/send-text` | `X-API-Key` | Envia mensagem manual |
| `GET /whatsapp/status` | `X-API-Key` | Status do número no WhatsApp Business |
| `POST /whatsapp/connect/callback` | `X-API-Key` | Troca o `code` do Embedded Signup por token |
| `GET /start`, `GET /chat` | só com `DEBUG_ROUTES=1` | Testar o bot sem WhatsApp |

## Segurança

- Credenciais só em variáveis de ambiente (`.env` não é versionado).
- `META_APP_SECRET` configurado → todo POST no webhook precisa ter assinatura válida.
- Rotas que enviam mensagens ou mexem em tokens exigem `ADMIN_API_KEY`; sem a chave configurada ficam desativadas.
- Logs mascaram o número do cliente e não registram o conteúdo das mensagens.

## Banco de dados

O bot usa a tabela `agendamentos` (`nome_cliente`, `servico`, `profissional`, `data`, `horario`, `status`).
Para impedir de vez dois agendamentos no mesmo horário, mesmo em casos de concorrência, recomenda-se um índice único. Teste antes em ambiente de homologação, pois ele falha se já existirem duplicados:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS agendamentos_horario_unico
    ON agendamentos (profissional, data, horario)
    WHERE status <> 'cancelado';
```

O código já trata a violação desse índice como "horário ocupado".

## Limitações conhecidas e próximos passos

- Serviços, barbeiros e horários de atendimento ainda estão fixos em `barbershop_flow.py`. O `db.py` já tem as funções para lê-los do banco (`load_services`, `load_barbers`, `load_working_hours`), mas o fluxo ainda não as usa.
- Sessões ficam em memória: se o servidor reiniciar, conversas em andamento são perdidas. Próximo passo: Redis ou tabela no Postgres.
- Single-tenant: um número de WhatsApp por instância. O fluxo de onboarding multi-barbearia (salvar token e `phone_number_id` por cliente) está marcado como `TODO` em `main.py`.
- Sem lembretes automáticos nem reagendamento/cancelamento de agendamentos já confirmados.
