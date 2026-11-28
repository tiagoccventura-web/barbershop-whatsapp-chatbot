# AtendeZap AI

Chatbot de agendamento para barbearias via WhatsApp Cloud API, feito com Python, FastAPI e PostgreSQL. O cliente conversa pelo WhatsApp, escolhe serviço, barbeiro, data e horário, e o agendamento é gravado no banco.

📂 **Código e documentação completa:** [atendezap-ai/atendezap-ai](atendezap-ai/atendezap-ai)

## Destaques

- Conversa guiada em 5 etapas, mostrando só horários livres
- Webhook da Meta com validação de assinatura (HMAC-SHA256)
- Tratamento de disputa pelo mesmo horário e de banco fora do ar
- Testes automatizados com pytest e CI no GitHub Actions
