# Deploy do backend IAgroMoz

Guia para pôr o backend em produção e mantê-lo. As variáveis estão em `.env.example`.

## 1. Processos

São três processos com o mesmo código e as mesmas variáveis de ambiente:

| Processo | Comando | Quantos |
|---|---|---|
| Web | `gunicorn iagromoz.wsgi` (lê `gunicorn.conf.py`) | 1 ou mais |
| Worker | `celery -A iagromoz worker -l info` | 1 ou mais |
| Agendador | `celery -A iagromoz beat -l info` | **exatamente 1** |

O `beat` corre as tarefas de `settings.CELERY_BEAT_SCHEDULE`:
- expirar reservas, a cada 15 min;
- limpar a auditoria, 1 vez por dia.

Com dois `beat` ao mesmo tempo, as tarefas correm a dobrar.

Serviços externos:
- PostgreSQL;
- Redis (cache, limites de pedidos e fila do Celery);
- Cloudinary (fotos);
- Gemini (IA);
- Sentry (opcional, recomendado).

Em cada deploy, antes de arrancar a web:

```bash
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput
```

## 2. Verificar a saúde

`GET /health/` devolve:
- `200 {"status": "ok", "database": "ok", "cache": "ok"}` quando está tudo bem;
- `503` quando a base de dados ou a cache falham.

Use este endereço:
- no balanceador de carga, para tirar de serviço uma instância com problemas;
- num monitor de disponibilidade (por exemplo UptimeRobot), a cada 1 a 5 minutos.

O endereço responde por HTTP interno (não é redirecionado para HTTPS) e não conta como visita.

## 3. Proxy e IP real

Se houver um balanceador ou um Nginx à frente, defina `TRUSTED_PROXY_COUNT=1` (ou o número de proxies). Sem isto:
- todos os utilizadores parecem vir do IP do proxy e partilham os mesmos limites de pedidos (5 logins por minuto para o site inteiro);
- o redirecionamento para HTTPS pode entrar em ciclo.

O proxy tem de acrescentar o IP do cliente ao `X-Forwarded-For` e enviar `X-Forwarded-Proto`. No Nginx:

```nginx
proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header Host              $host;
```

Se não houver proxy, deixe `TRUSTED_PROXY_COUNT=0`. Os cabeçalhos `X-Forwarded-*` são então ignorados, porque qualquer pessoa os pode inventar.

## 4. Migrações (passam a estar no git)

As migrações de `api/migrations/` agora fazem parte do código. Nunca correr `makemigrations` no servidor.

### Primeira vez num servidor que já existia
Até agora, cada servidor gerava as suas próprias migrações. Para passar às do git sem mexer nos dados:

1. **Fazer backup da base de dados** (secção 6).
2. Com o código **antigo** ainda no servidor, confirmar que a base corresponde aos modelos atuais:
   ```bash
   python manage.py makemigrations --check --dry-run   # deve dizer "No changes detected"
   ```
   Se não disser, há diferenças. Parar e corrigir antes de continuar.
3. Fazer deploy do código novo e registar a migração inicial como já aplicada (as tabelas já existem):
   ```bash
   python manage.py migrate api 0001 --fake
   python manage.py migrate --noinput        # aplica só as novas (0002, 0003...)
   ```
4. Confirmar:
   ```bash
   python manage.py showmigrations api
   ```
   Tudo deve aparecer com `[X]`.

A migração `0001_initial` do git foi gerada a partir dos modelos do `main` (commit `eaf0059`) e é igual à que um `makemigrations` produz com esse código.

### Daí em diante
Quem mudar um modelo gera a migração na sua máquina (`makemigrations`), revê-a e põe-na no mesmo PR. O CI falha se faltar uma migração.

## 5. Monitorização e logs

- **Sentry:** definir `SENTRY_DSN`. Os erros chegam com o contexto do pedido, mas sem dados pessoais (`send_default_pii=False`).
- **Logs:** em contentores, `LOG_TO_FILES=False`. Tudo vai para o stdout, que o alojamento guarda. O gunicorn também escreve os acessos no stdout.

## 6. Cópias de segurança

O mínimo antes de abrir ao público:

- **Backup diário** do PostgreSQL, guardado pelo menos **30 dias**, **fora** do servidor da base de dados. Num PostgreSQL gerido, ligar os backups automáticos do fornecedor.
- **Testar o restauro** antes do lançamento e depois uma vez por mês. Um backup que nunca foi restaurado não conta como backup.

Manualmente:

```bash
# Backup (formato comprimido)
pg_dump --format=custom --no-owner "$DATABASE_URL" > iagromoz_$(date +%F).dump

# Restaurar numa base vazia (por exemplo, para testar)
createdb iagromoz_restauro
pg_restore --no-owner --dbname=iagromoz_restauro iagromoz_2026-12-22.dump
```

As fotos ficam no Cloudinary. Confirmar no plano do Cloudinary como se faz o backup delas.

## 7. Lista de verificação antes de abrir ao público

- [ ] `DEBUG=False`, `DJANGO_SECRET_KEY` longa e única, `ALLOWED_HOSTS` só com o domínio da API
- [ ] `CORS_ALLOW_ALL_ORIGINS=False` e `CORS_ALLOWED_ORIGINS` com os domínios do frontend
- [ ] `DJANGO_ADMIN_URL` diferente do padrão
- [ ] `REDIS_URL` definido; worker e **um** beat a correr
- [ ] `TRUSTED_PROXY_COUNT` certo para o alojamento
- [ ] `python manage.py check --deploy` sem avisos importantes
- [ ] `/health/` a responder 200 e ligado ao monitor
- [ ] `SENTRY_DSN` definido e um erro de teste visto no Sentry
- [ ] Backup diário ligado e **um restauro testado**
- [ ] `PAYMENTS_ENABLED=False` até haver um fornecedor real
- [ ] Chaves reais do Gemini e do Cloudinary
- [ ] CI verde no commit que vai para produção
