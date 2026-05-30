# MIGRATION — перевод живых ботов на общий движок `tg-agent-runtime`

> Этот репозиторий — **единый движок** для всех Telegram-агентов (форк
> `telegram-ai-agent` + косметика F1–F6 + расфиксенные хардкоды). Цель миграции:
> свести две разъехавшиеся копии движка (neuroshtab и cosmos-test) в один апстрим,
> чтобы косметика и фичи ставились всем агентам разом, а конкретный агент задавался
> только `.env` + `topic_config.json` + папкой-мозгом.
>
> **Живые боты во время миграции НЕ трогаются. Переключение — по одному, с проверкой.**

---

## Что уже сделано в этом репо (фундамент)

- Кодовая база движка взята из `neuroshtab` (с косметикой, мерж `cb303b6`), без
  персональных данных: нет `.env`, `topic_config.json`, `data/`, `tmux_sessions/`,
  рантайм-state и токенов. Есть `.env.example` и `topic_config.example.json`.
- Расфикшены 4 хардкода (детали — в `docs/icoach-upgrade/foundation-build-report.md`
  офиса):
  1. Префикс tmux-сессий → поле `tmux_session_prefix` в Settings (env
     `TMUX_SESSION_PREFIX`), нейтральный дефолт `tga-`. Проброшен в `TmuxManager`
     через `__main__.py` → `make_session_name`.
  2. Имя бренда «НейроШтаб» в `messages.py` → плейсхолдер `{brand}` + хелпер
     `brand_name()` (env `BOT_BRAND_NAME`). Подставляется в `commands.py`.
  3. Дефолт `file_cache_dir` обезличен (`/tmp/tg-agent-cache`).
  4. Имя пакета в `pyproject.toml` → `tg-agent-runtime`.
- Тесты: `38/38` проходят (`uv run pytest`).

Изоляция агентов теперь достигается **разными значениями `.env`**, а не разными
копиями кода.

---

## Модель запуска (целевая)

Один клон движка обслуживает N агентов. Каждый агент запускается из своего
каталога-инстанса (свой cwd), движок берётся через `uv run --project`:

```
/home/cosmos/tg-agent-runtime/        ← единый движок (этот репо), один клон
/home/cosmos/<agent>-bot/             ← каталог-инстанс: .env + topic_config.json + data/ + tmux_sessions/
<папка-мозг агента>                   ← cwd, указывается в topic_config.json (CLAUDE.md + .claude/skills)
```

Запуск инстанса:
```bash
cd /home/cosmos/<agent>-bot \
  && uv run --project /home/cosmos/tg-agent-runtime telegram-bot
```

`.env` каждого инстанса задаёт:
- `TELEGRAM_BOT_TOKEN`, `ALLOWED_USER_IDS`
- `TMUX_SESSION_PREFIX` — **обязательно уникальный на агента** (сохраняет изоляцию
  существующих tmux-сессий!)
- `BOT_BRAND_NAME` — имя в приветствии
- `PROJECT_ROOT`, `DEFAULT_CWD`, `FILE_CACHE_DIR`, `TOPIC_CONFIG_PATH`,
  `TMUX_SESSIONS_DIR`, `BOT_LANG`

---

## Порядок миграции (безопасный, по одному боту)

Порядок: сначала тест на третьем боте → потом icoach (он без косметики, выигрывает
больше всех, низкий риск) → последним neuroshtab (эталон косметики, переключаем
когда уверены).

### Шаг 0. Подготовка (не трогает прод)
1. Склонировать этот репо на VPS как `/home/cosmos/tg-agent-runtime` (уже собран
   локально; добавить remote и `git clone`, либо `git pull`).
2. `uv sync --project /home/cosmos/tg-agent-runtime` — поставить зависимости.
3. Прогнать `uv run pytest` — должно быть `38 passed`.

### Шаг 1. Тестовый инстанс на НОВОМ боте
1. Создать бота у @BotFather, получить токен.
2. `mkdir -p /home/cosmos/test-bot/{data,tmux_sessions}`.
3. Скопировать `.env.example` → `/home/cosmos/test-bot/.env`, заполнить:
   `TMUX_SESSION_PREFIX=test-`, `BOT_BRAND_NAME=Test`, токен, свой user_id,
   `TOPIC_CONFIG_PATH`/`TMUX_SESSIONS_DIR`/`FILE_CACHE_DIR` внутрь инстанса.
   `chmod 600 .env`.
4. `topic_config.json` из `topic_config.example.json` — тред → персона → cwd (любая
   тестовая папка-мозг).
5. Запустить в отдельной tmux-сессии. Проверить, что доезжают: косметика (👀,
   typing, blockquote/expandable, код-блоки), приветствие с нужным брендом,
   изоляция tmux-сессий (префикс `test-`).

### Шаг 2. Переключить icoach (СЕЙЧАС без косметики — выигрывает больше всех)
> icoach запускается из `cosmos-test/telegram-ai-agent` (без косметики, префикс `cc-`).

1. **Остановить** текущую сессию icoach (tmux `icoach-bot`) — в окно обслуживания.
2. В `/home/cosmos/icoach-bot/.env` добавить/выставить:
   - `TMUX_SESSION_PREFIX=cc-` ← **критично**: сохраняет имена существующих
     CC-сессий коуча, чтобы не осиротить активные tmux-панели.
   - `BOT_BRAND_NAME=Атлас` (или нужное имя коуча).
3. Сменить команду запуска: вместо `--project /home/cosmos/cosmos-test/telegram-ai-agent`
   указать `--project /home/cosmos/tg-agent-runtime`. cwd инстанса (`icoach-bot`) и
   живой мозг `neuro-coach-personal` НЕ трогаем — он уже = cwd в `topic_config.json`.
4. Запустить, проверить: бот отвечает; **косметика теперь есть** (👀, typing,
   blockquote/код); сессии коуча восстановились под префиксом `cc-`; память коуча
   на месте.
5. **Проверка доезда косметики до icoach** (главный критерий шага): отправить боту
   сообщение → должна появиться реакция 👀 и индикатор «печатает…»; ответ с
   markdown-списком/цитатой → отрендерен как `•`/`<blockquote>`; код в ```` ``` ````
   → как `<pre><code>`. Если что-то не появилось — откатить ExecStart на cosmos-test
   и разобраться (две попытки максимум, потом эскалация).

### Шаг 3. Переключить neuroshtab (эталон косметики, последним)
1. Остановить tmux-сессию `neuroshtab-bot`.
2. В `.env` neuroshtab выставить `TMUX_SESSION_PREFIX=nsh-` (сохранить изоляцию
   существующих `nsh-` сессий), `BOT_BRAND_NAME=НейроШтаб`.
3. Сменить запуск на `uv run --project /home/cosmos/tg-agent-runtime telegram-bot`
   (cwd остаётся `/home/cosmos/neuroshtab` ради его `.env`/`topic_config.json`/state,
   ИЛИ перенести инстанс в `/home/cosmos/neuroshtab-bot/` — на выбор).
4. Запустить, проверить косметику и тред «Копирайтер».
5. Старую копию кода neuroshtab заархивировать (`_archive/`), **не удалять** — откат.

### Шаг 4. После миграции
- Обновление косметики/фич всем агентам = `git pull` в
  `/home/cosmos/tg-agent-runtime` + рестарт инстансов. Форк-дрейф закрыт.
- (Опц.) systemd templated unit `tg-agent@<name>.service` для автостарта при reboot —
  см. дизайн-док `unified-agent-repo-design.md`.

---

## Чек-лист «косметика доехала до icoach»

После Шага 2 у icoach должны работать все 5 фич (раньше их не было):

- [ ] (F5) Эмодзи-статусы: 🧠 thinking / 📖 read / ⚙️ execute / ✅ done / ⚠️ warn.
- [ ] (F6) «печатает…» во время обработки.
- [ ] (F4) Реакция 👀 на входящее (снимается по завершении). Управляется
      `ENABLE_REACTIONS` в `.env`.
- [ ] (F1/F2) `> цитата` → `<blockquote>`, длинный блок → `expandable`, списки → `•`.
- [ ] Код-блоки ```` ```lang ```` → `<pre><code class="language-…">`.

Если хоть один пункт не доехал — значит подцепился старый движок или не та копия;
проверить `--project` путь в команде запуска.

---

## Важные инварианты (НЕ нарушать)

- `.env` **никогда** не коммитится (в `.gitignore`), только в каталоге-инстанса,
  `chmod 600`.
- `TMUX_SESSION_PREFIX` уникален на каждого агента — иначе сессии разных ботов
  столкнутся по имени.
- Приватные мозги (коуч `neuro-coach-personal`) остаются в своих приватных репо,
  в общий движок не попадают.
- Живые боты переключаются по одному, с проверкой и возможностью отката на старую
  копию.
