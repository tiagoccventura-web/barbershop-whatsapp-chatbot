"""Carrega o arquivo .env (se existir) antes de qualquer leitura de variável de ambiente.

Importe este módulo antes de ler os.environ / os.getenv:  import config  # noqa: F401
Se python-dotenv não estiver instalado (ex.: produção, onde as variáveis já vêm
do ambiente), simplesmente não faz nada.
"""

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass
