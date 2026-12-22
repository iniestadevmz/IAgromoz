# CI (GitHub Actions) — por ativar

`backend-ci.yml` corre em cada push e PR: verificação do Django, migrações
completas, migrações numa base PostgreSQL vazia e os testes (pytest).

Para ativar, o dono do repositório move o ficheiro para
`.github/workflows/backend-ci.yml` (no GitHub: abrir o ficheiro → editar →
mudar o caminho no nome → commit). Ficou aqui porque gravar ficheiros em
`.github/workflows/` exige uma permissão extra do GitHub.
