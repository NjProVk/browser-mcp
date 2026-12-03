# EasyBrowser

Лёгкая Python-библиотека для парсинга: нативный HTTP-клиент и полноценный Chromium,
который запускается только для страниц с JavaScript. Синхронный и асинхронный API,
CSS-селекторы, HTTP/SOCKS-прокси, изолированные сессии и параметр `privacy=True`.

В 0.5.0 добавлены явное сохранение/восстановление состояния открытых origin,
ожидания навигации/сетевого покоя по уже включённым CDP-событиям и HTTP-скачивание
с записью сразу в файл. Новые функции работают по запросу, без новых зависимостей,
подмен отпечатка и постоянно работающих наблюдателей.
[Подробное руководство для ИИ и статус восьми предложений](docs/ai/README.md).

В 0.4.2 обработчик Turnstile ждёт пассивно и позволяет проверке завершиться естественно.
Внутренние чтения больше не создают пользовательскую активацию. Исправлено закрытие
вручную закрытого браузера/вкладки и освобождение контекстов пула после внешнего закрытия.

В 0.4.1 исправлены профиль iframe в отдельных процессах и их workers, включая вложенные
фреймы. Истечение `turnstile_timeout` теперь возвращает живую страницу со статусом
`timeout`. Промежуточный пустой документ при перезагрузке не считается успешной проверкой.

В 0.4.0 добавлены `auto_turnstile=True/False`, статус проверки и ограниченное ожидание
checkbox Cloudflare, а также завершение собственного дерева процессов при сбое транспорта.

В 0.3.0 профиль согласован с dedicated/module/nested/shared/service workers.
На `deviceandbrowserinfo.com/are_you_a_bot` проверены обычный и расширенный режимы:
`isBot=false`, `hasInconsistentWorkerValues=false`, остальные показанные флаги `false`.
Отдельный прогон открыл указанную статью DataDome с HTTP 200 после ожидания заголовка статьи;
это не устанавливает точную причину предыдущего промежуточного 403.
Для Canvas/Audio/WebGL есть `privacy="extended"`; Math включается отдельно.
[Подробности профилей, шрифтов, emoji и границы подмены](docs/PRIVACY.md).

HTTP-транспорт работает через `curl_cffi` — мост Python к нативному curl. HTML разбирается
нативным Lexbor через `selectolax`. Рендер управляется собственным CDP-клиентом по WebSocket,
без webdriver и скачивания отдельной копии браузера. Используется установленный Chrome,
Chromium или Edge; собственного движка JavaScript/CSS здесь нет.

**Полностью невидимого браузера и гарантии прохождения Google CAPTCHA нет.**
В версии 0.2.0 пробный Google-поиск с `headless=True` 21 октября 2026 года вернул
HTTP 200 и 9 заголовков выдачи. Это результат одной проверки, а не гарантия будущих запросов.
Проверки учитывают также IP, репутацию прокси, историю сессии, TLS и поведение.

Исправлен воспроизводимый сигнал Pixelscan `IsDevtoolOpen`: убран ненужный `Runtime.enable`.
В проверке на Chrome 155 он стал `Clear`; при повторном включении `Runtime.enable` снова
получался `Detected`. Нативный размер окна согласован с viewport. В privacy-режиме
User-Agent нормализован без `HeadlessChrome`, а Client Hints сохраняют реальную версию Chromium.

## Установка

Python 3.11+. Проверено на Windows, Python 3.13.12, Chrome 155.
Поиск браузера предусмотрен также для Linux/macOS, но эти ОС здесь не проверялись.

```powershell
uv sync
uv run easybrowser doctor
uv run python examples/quickstart.py
```

Или установите пакет в своё окружение:

```powershell
python -m pip install .
python -m easybrowser doctor
```

`uv.lock` фиксирует проверенные версии. Три прямые зависимости: `curl_cffi`,
`selectolax`, `websockets`. Chromium не входит в размер пакета. Для HTTP-режима
браузер не нужен. Путь к нему задаётся через `executable=...` или `EASYBROWSER_EXECUTABLE`.

## Быстрые запросы

```python
from easybrowser import Browser

with Browser(privacy=True, seed=42, proxy=None) as browser:
    response = browser.get("https://example.com")
    response.raise_for_status()
    print(response.status_code, response.elapsed)
    print([node.text() for node in response.css("p")])
    print(browser.browser_started)  # False: Chromium не запускался
```

`get`, `post` и `request(method, url, **kwargs)` возвращают `Document`:
`url`, `status_code`, `headers` (нижний регистр ключей), `content`, `text`, `elapsed`,
`mode`, `json()`, `css()`, `css_first()`, `raise_for_status()`.
HTML-дерево строится при первом обращении к селекторам.
`css_first()` возвращает `None`, если элемента нет.

Доступны параметры curl: `params`, `headers`, `data`, `json`, `timeout`, `allow_redirects`,
`verify` и др. Ответ `Document` целиком хранится в памяти; `stream=True` отклоняется.
Для больших файлов используйте `browser.download(url, path)` — запись прямо в файл
без накопления body. Метод возвращает `Download` с `path`, `url`, `status_code`,
`headers`, `bytes_written`, `elapsed`. При HTTP >=400, сетевой/дисковой ошибке и отмене
временный файл удаляется, существующий целевой файл сохраняется. Родительская папка
должна существовать. HTTP-сессия, cookies, TLS и прокси переиспользуются; Chromium не запускается.
Небольшие синхронные записи в curl callback ограничивают память, но медленный диск
может задерживать event loop. Публичного генератора чанков и browser downloads нет.
HTTP-режим не исполняет JavaScript. Ошибка 403/429 возвращается как обычный ответ:
автоматических повторов и переключения транспорта нет.

## JavaScript, формы и скриншоты

```python
from easybrowser import Browser

with Browser(privacy=True, headless=True) as browser:
    with browser.open("https://example.com") as page:
        print(page.evaluate("document.title"))
        print(page.text("body"))
        document = page.snapshot()  # Снимок DOM с CSS-селекторами
        page.screenshot("page.png", full_page=True)

    # Для своего сайта с динамической выдачей:
    # document = browser.render(url, wait_for=".product-card")
    # with browser.open(url) as page:
    #     page.fill("input[name=q]", "query")
    #     page.click("button[type=submit]")
    #     page.wait_for(".result", timeout=10, visible=True)
```

`open()` оставляет вкладку открытой; используйте её контекстный менеджер или `page.close()`.
`render()` возвращает снимок и закрывает вкладку. Браузер используется повторно до выхода
из `with Browser(...)`. Для максимальной скорости переходите через `page.goto(url)`
в уже открытой вкладке.

По умолчанию `goto/open` ждут `DOMContentLoaded`. Допустимы `wait_until="load"`, `"commit"`
и явный `"networkidle"` с `idle_time=0.5`, `max_inflight=0`. `load` может долго ждать
сторонние ресурсы. Для готовности данных приложения используйте конкретный `wait_for()`.
Сетевой покой учитывает наблюдаемые запросы CDP-сессии страницы, исключая WebSocket/EventSource;
отдельные OOPIF/worker-сессии не суммируются. Слушатели устанавливаются перед навигацией
и удаляются после ожидания. Обычный режим не включает дополнительное отслеживание.
`page.wait_for_network_idle()` видит только запросы, начавшиеся после его вызова.
Клик по умолчанию не ждёт навигацию. Для ожидаемого перехода —
`page.click(selector, wait_navigation=True, timeout=10)` либо `with page.expect_navigation(): ...`.
В async API используется `async with page.expect_navigation(): ...`.
`fill` предназначен для input/textarea и генерирует input/change; `click` отправляет мышь через CDP.

По умолчанию блокируются изображения, медиа и шрифты. CSS и JavaScript включены.
Для точных скриншотов задайте `block_resources=()`. Блокировка по типу ресурса работает
и с URL без расширения. Часть сайтов зависит от заблокированных ресурсов.

`headless=False` открывает обычное окно. Это API для парсинга и управления страницами;
отдельной собственной панели адреса и закладок в проекте нет.

## Checkbox Cloudflare Turnstile

```python
from easybrowser import Browser

with Browser(
    privacy=True, headless=True,
    auto_turnstile=True,       # False по умолчанию
    turnstile_timeout=25,      # Ожидание обнаруженной проверки, секунды
    timeout=35,               # Таймаут навигации; ожидание проверки — отдельно
    block_resources=(),
) as browser:
    with browser.open("https://rucaptcha.com/demo/cloudflare-turnstile-challenge") as page:
        print(page.challenge_status)
        page.screenshot("turnstile.png", full_page=True)
```

Параметр доступен у `Browser`, `AsyncBrowser` и `pool.session(auto_turnstile=True)`.
Сначала обработчик слушает уже включённые события Page/Network: URL challenge iframe
и заголовок `cf-mitigated: challenge`. До обнаружения iframe нет обхода DOM или JS-опроса
страницы. После загрузки iframe он оставляет 3 секунды на естественное завершение
проверки; успешный переход завершается сразу после стабилизации документа, без нажатия.
Если виджет остаётся, обработчик находит iframe
`https://challenges.cloudflare.com/cdn-cgi/challenge-platform/...`,
включая закрытые shadow roots, и отправляет нажатие мыши в найденный checkbox.
Учитываются прокрутка, масштабирование iframe, перекрывающие элементы и видимость.
Уже отмеченные, отключённые и скрытые элементы пропускаются. Случайные checkbox
на основной странице не нажимаются. Максимум три нажатия за один явный `goto()`;
каждый найденный checkbox получает не более одного нажатия.

`open/goto` с обычным ожиданием дополнительно ждут обнаруженную проверку.
Если она не завершилась за `turnstile_timeout`, возвращается открытая страница с
`page.challenge_status.state == "timeout"`; можно получить URL, выполнить JS или снять
скриншот. Автонажатия после этого останавливаются до следующего явного `goto()`.
Если исключение нужно явно, вызовите `page.wait_for_challenge(raise_on_timeout=True)`:
оно поднимет `NavigationError`, оставив страницу открытой. Ошибки сети, таймаут самой
навигации и отмена задачи по-прежнему передаются вызывающему коду. Полное время `goto`
может включать оба бюджета: `timeout` для навигации и затем `turnstile_timeout`.
`wait_until="commit"` возвращает управление раньше; обработчик продолжает работать в фоне.
Для виджета, который сайт создаёт позднее, ждите нужный результат приложения через
`page.wait_for(...)`; `page.wait_for_challenge(timeout=...)` проверяет уже присутствующий виджет.
Статус `page.challenge_status` содержит `state`, `detected`, `clicks`, `reloads`, `error`.
`reloads` — число переходов основного документа во время обнаруженной проверки;
само по себе оно не указывает причину повторной проверки.
Состояния: `disabled`, `idle`, `waiting`, `clicked`, `cleared`, `timeout`.
`clicked` означает отправленное нажатие. `cleared` означает, что проверка исчезла либо
страница получила ответы всех стандартных виджетов; серверное принятие токена отдельно
этим не подтверждается. На страницах без обнаруженной проверки фонового polling нет.

Отключение CDP при загрузке не включено: локальная проверка detach + reload показала
сброс профиля — снова появились HeadlessChrome, исходные CPU/RAM, часовой пояс и GPU.
Исправление 0.4.1 применяет профиль к дочерним процессам до запуска их скриптов,
сохраняя управление браузером. `Runtime.enable` по-прежнему не используется.

Проверка rucaptcha на 0.4.2 в этом окружении: с `privacy=True, auto_turnstile=True`
оба режима получили HTTP 200 и текст «Капча успешно пройдена!». Headless — 4,36 с,
headed — 4,47 с от старта примера до снимка страницы; в обоих `state="cleared"`,
`clicks=0`, `reloads=1`, ошибки профиля отсутствуют. Эти времена относятся к конкретным
запускам, без прокси, на установленном Chrome. В 0.4.1 тот же включённый обработчик
получал повторные 403; отключение обработчика позволяло headed завершить проверку.
Исправление убрало раннее вмешательство и не подставляет ответы, токены или результаты теста.

Воспроизводимый пример сохраняет фактический результат и скриншот:

```powershell
uv run python examples/turnstile.py --output output/turnstile.json
uv run python examples/turnstile.py --native --output output/turnstile-native.json
uv run easybrowser render https://example.com --auto-turnstile --turnstile-timeout 25
```

CLI сохраняет HTML/скриншот и возвращает код 1 при HTTP-ошибке или таймауте проверки;
статус и счётчики проверки выводятся в stderr.

Дополнительная проверка реального виджета с официальным тестовым ключом Cloudflare,
который принудительно показывает checkbox: один клик, callback получен,
`state="cleared"`. Тестовый ключ подтверждает работу взаимодействия с виджетом;
это не результат прохождения production-проверки rucaptcha.
Ключи описаны в [документации Cloudflare](https://developers.cloudflare.com/turnstile/troubleshooting/testing/).
Пример `uv run python examples/turnstile_test_widget.py` запускает localhost-сервер,
загружает настоящий виджет Cloudflare и сохраняет JSON и PNG в `output/`.

## Собственный JavaScript

```python
with Browser(privacy=True, init_scripts=["window.myFlag = 123;"]) as browser:
    browser.add_init_script(
        "window.onTargetSite = true;",
        url_pattern="https://example.com/*",
    )
    with browser.open("https://example.com") as page:
        title = page.evaluate("document.title")
        result = page.call(
            "async (selector, suffix) => ({text: document.querySelector(selector).textContent + suffix})",
            "title", "!",
        )
        print(title, result)
```

`evaluate(expression)` исполняет JS сейчас и ожидает Promise. `call(function, *args)`
передаёт аргументы через JSON и возвращает сериализуемый результат без склеивания аргументов
с кодом вручную. `add_init_script` исполняется до скриптов страницы при последующих навигациях.
`evaluate` и `call` по умолчанию используют `user_gesture=False`: чтение страницы
не создаёт нажатие или пользовательскую активацию. Для собственного JS, которому
намеренно требуется такая активация, доступен `user_gesture=True`.
`url_pattern` поддерживает `*` и `?`, сравнивается с полным URL, с учётом регистра.
У `page.add_init_script` есть возвращаемый идентификатор и `remove_init_script(id)`.
Скрипты Browser применяются к существующим вкладкам при следующей навигации и к новым вкладкам.

## 100 независимых сессий на сервере

Используйте `AsyncBrowserPool`: ограниченное число экземпляров Chromium разделяет
100 изолированных BrowserContext. У каждого контекста свои cookies, localStorage,
сетевые настройки/прокси и параметры страниц. Контекст создаётся при первом рендере;
одни HTTP-запросы браузер не запускают.

```python
import asyncio
from easybrowser import AsyncBrowserPool

async def main(url, proxies):  # proxies: список из 100 proxy URL или None
    async with AsyncBrowserPool(
        processes=2, max_pages=8, max_sessions=100,
        temp_dir="/srv/easybrowser-tmp", cleanup=True, headless=True,
    ) as pool:
        sessions = [pool.session(seed=i, proxy=proxy) for i, proxy in enumerate(proxies)]

        async def job(session):
            async with await session.open(url) as page:
                return await page.call("() => ({title: document.title})")

        results = await asyncio.gather(*(job(session) for session in sessions))
        print(pool.stats)
        return results
```

`processes=2` — два корневых процесса Chromium с дочерними renderer/network/GPU-процессами,
а не два процесса ОС всего. `max_pages=8` ограничивает одновременно открытые управляемые
вкладки; остальные запросы создания вкладок ожидают свободный слот. Закрывайте страницы
контекстным менеджером, иначе удерживаемые страницы займут все слоты.

Контексты сохраняются при закрытии вкладок и удаляются при `session.close()` или закрытии
пула. Хранилища контекстов изолированы, но это не 100 виртуальных машин: бинарник Chromium,
его дочерние службы и часть памяти общие. Сбой экземпляра Chromium затрагивает его контексты.
Флаги запуска, `headless`, `mask_automation`, `temp_dir` и `cleanup` задаются на пул;
прокси, fingerprint, init scripts и HTTP-сессия — на каждый `pool.session(...)`.
Для синхронного кода есть `BrowserPool` с теми же параметрами и `pool.session(...)`.

В пуле контексты off-record и не являются постоянными профилями на диске. `cleanup=False`
сохраняет папки процессов для диагностики, но не превращает контексты в постоянные профили.
Нужен отдельный профиль процесса на каждую сессию — используйте отдельные `Browser`;
это дороже по памяти. `seed` делает настройки повторяемыми, но не гарантирует уникальность
всех 100 отпечатков: набор реалистичных пресетов конечен.

Измерение на локальном HTML, Windows/Chrome 155: 100 контекстов, 2 экземпляра Chromium,
8 активных вкладок, первый проход 7,19 с; пиковая сумма RSS около 1897 МиБ,
после закрытия вкладок при сохранении 100 контекстов — около 1363 МиБ.
Сумма RSS повторно учитывает общую память процессов; это не точная оценка уникальной RAM.
Реальные тяжёлые страницы требуют другого объёма памяти и времени.

Начинайте серверный прогон с этих лимитов, затем измеряйте свои страницы скриптом
`benchmarks/scaling.py`. Увеличение `max_pages` повышает активную нагрузку и память.
`max_pages` относится к рендеру; параллельность HTTP задаётся через `concurrency` каждой сессии.
На Linux для `headless=True` графический сеанс не нужен; для `headless=False` нужен DISPLAY.
Linux-ветка предусмотрена, но текущие тесты выполнены на Windows.

Готовый пример: `examples/pool_100.py`. Он принимает `--proxy-file` с одним proxy URL на строку,
`--sessions`, `--processes`, `--max-pages` и `--temp-dir`.

## Временная папка и очистка

```python
with Browser(temp_dir=r"D:\browser-temp", cleanup=True, privacy=True) as browser:
    browser.render("https://example.com")
    print(browser.profile_path)  # D:\browser-temp\easybrowser-<random>
```

`temp_dir` — родительская папка; создаётся, если её нет. Внутри создаётся собственная
папка `easybrowser-*` с профилем, кешем, журналом и временными файлами процесса.
Системные TMP/TEMP/TMPDIR передаются процессу с указанием его собственной подпапки.
Загрузки файлов по умолчанию запрещены, чтобы не записывать их в пользовательский Downloads.

`cleanup=True` по умолчанию удаляет созданную папку после остановки Chromium.
`cleanup=False` оставляет её, путь доступен через `profile_path` после закрытия.
Родительская папка и соседние файлы не удаляются: перед рекурсивным удалением проверяются
абсолютный путь и метка владельца. Уборка больших папок выполняется в отдельном потоке.
В пуле есть `pool.profile_paths`, по одной папке на экземпляр Chromium, а не на контекст.
HTTP-режим не создаёт браузерный профиль. Аварийное завершение Python/SIGKILL не позволяет
выполнить финальную очистку — для него нужен внешний сборщик временных папок.

### Если прокси перестал отвечать

Переход завершается ошибкой сети или по `timeout`; прямого подключения вместо прокси нет.
Если пользователь уже закрыл окно Chrome, вкладку или контекст, последующий `close()`
и выход из `with` завершают очистку без `BrowserClosedError`. Повторный `close()` безопасен.
Операции чтения/навигации после закрытия по-прежнему сообщают об ошибке закрытого браузера.
Вызовы `with Browser(...)` / `async with AsyncBrowser(...)` закрывают Chromium при выходе,
включая выход по исключению. Если исключение перехвачено внутри блока, браузер остаётся
доступен для повторного использования до `close()` или выхода из блока — это живая сессия,
а не отдельный зависший процесс.

Закрытие вкладок выполняется параллельно с отдельными короткими таймаутами CDP.
Сбой `Browser.close`, отключение WebSocket или отмена задачи закрытия не пропускают
завершение процессов. На Windows Chromium включён в отдельный Job Object с
`KILL_ON_JOB_CLOSE`; на Linux/macOS используется собственная группа процессов.
Очищается только дерево этого экземпляра, другие запущенные браузеры не затрагиваются.
В пуле закрытие сессии освобождает её контекст и слоты вкладок; общие процессы живут
до `pool.close()`. Отказ прокси одного контекста не закрывает соседние сессии.

На Windows закрытие Job Object при завершении самого Python также завершает включённые
в него процессы. Это не удаляет временные файлы. Для Linux/macOS при `SIGKILL` Python
нужен внешний supervisor/cgroup для аварийного завершения дерева. В этой среде проверен
Windows; реализация групп процессов для других ОС здесь не запускалась.

## Параллельная работа

```python
import asyncio
from easybrowser import AsyncBrowser

async def main():
    async with AsyncBrowser(concurrency=20, privacy=True) as browser:
        results = await browser.fetch_many(
            ["https://example.com", "https://example.org"],
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                print(type(result).__name__)
            else:
                print(result.status_code, result.url)

asyncio.run(main())
```

Пул создаёт ограниченное число задач; результаты сохраняют порядок URL. Список URL и ответы
хранятся в памяти, поэтому большие обходы подавайте порциями. При `return_exceptions=False`
ошибка задачи отменяет пакет и поднимает `ExceptionGroup`. HTTP 4xx/5xx сами по себе исключения
не вызывают. Для JavaScript есть `await browser.new_page()`, `await browser.open()` и
`await page.goto()`; разные вкладки работают параллельно.

Один `AsyncBrowser` привязан к одному event loop. Закрывайте его после завершения активных
операций. Синхронный `Browser` обслуживает свой event loop в одном потоке.
На Windows стандартный Proactor loop вызывает предупреждение curl и дополнительный
selector-поток; это поддерживаемый режим. В `examples/parallel.py` есть вариант с локальным
`asyncio.Runner(loop_factory=asyncio.SelectorEventLoop)` без изменения глобальных настроек.

## Прокси

```python
Browser(proxy=None)  # Прямое подключение, системные/ENV-прокси игнорируются
Browser(proxy="http://127.0.0.1:8080")
Browser(proxy="http://user:password@host:8080")
Browser(proxy="https://user:password@host:8443")
Browser(proxy="socks5h://host:1080")
```

Прокси задаётся на сессию и применяется к HTTP и рендеру. При его сбое нет отката на прямое
соединение. В HTTP-режиме поддерживается SOCKS5 с паролем; в Chromium — SOCKS5 без пароля,
HTTP/HTTPS с паролем. Авторизованный SOCKS для рендера отклоняется до запуска браузера.
`socks5h` передаёт DNS-разрешение прокси; для SOCKS в Chromium также отключено локальное
разрешение целевых имён. Локальные адреса тоже идут через выбранный прокси,
а соединение управления CDP остаётся на loopback.

Логин/пароль нужно URL-кодировать при наличии специальных символов. Учётные данные
HTTP-прокси не передаются в ответ на запрос авторизации самого сайта. Для CLI можно
задать `EASYBROWSER_PROXY`, чтобы не передавать пароль в аргументах команды.

Локальные тесты проверяют HTTP-прокси с авторизацией, SOCKS5, SOCKS5 с паролем в HTTP-режиме
и удалённое DNS-разрешение. TLS до HTTPS-прокси отдельно не проверялся.

## Что меняет privacy=True

Один профиль сохраняется между вкладками и переходами. `seed` делает его воспроизводимым.
Без seed создаётся новый профиль.

- Язык JavaScript, navigator.languages и Accept-Language нативно через CDP.
- Часовой пояс через CDP; реальные UTC-часы не меняются.
- Размер viewport/screen и масштаб 1.
- `navigator.hardwareConcurrency` — число логических ядер, не процессов ОС.
- `navigator.deviceMemory` (JS, если значение отличается) и строки WebGL.
- User-Agent без маркера HeadlessChrome с реальными версиями/платформой Client Hints.
- `navigator.webdriver` через параметр запуска Blink `AutomationControlled`.
- Ограничение непроксируемого UDP WebRTC; применяется также при использовании прокси.

```python
from easybrowser import Browser, Fingerprint

profile = Fingerprint(
    locale="en-GB", timezone="Europe/London",
    width=1920, height=1080, hardware_concurrency=8, device_memory=8,
)
with Browser(fingerprint=profile) as browser:
    pass
```

Часть параметров задаётся нативно через CDP, часть — скриптом до скриптов страницы.
Эти JS-переопределения обнаружимы. WebGL меняет строки, а не реальную видеокарту и результат
рендеринга. В стандартном режиме Canvas/Audio остаются нативными; в расширенном защищены
поддерживаемые методы чтения данных. Шрифты ОС, WebGPU, AudioWorklet
и автоматически открытые сайтом окна не получают полной маскировки. Профиль применяется
к iframe в отдельных процессах и их workers. API относится к явно
созданным вкладкам; полного API iframe/popups пока нет. Платформа и версия браузера берутся
у установленного Chromium. Один локально перехваченный HTTPS-документ нужен при первом
рендере для чтения нативных Client Hints; внешний запрос к этому адресу не отправляется,
результат кешируется на экземпляр Chromium. `mask_automation=False` в Fingerprint отключает
параметр запуска для webdriver; в пуле он должен совпадать с настройкой пула.

Подмена `device_memory=8` при реальном значении 32 обнаруживается Pixelscan как изменение
JS-getter. На Chrome 155 в этом окружении получались `IsDevtoolOpen=Clear`,
`HeadlessChrome=Clear`, `AdvancedBotDetection=Clear`, но `DeviceMemory=Detected`.
Если нужна нативная память без этого переопределения, задайте
`Fingerprint(device_memory=None)` или `replace(Fingerprint.generate(seed), device_memory=None)`.
В этом варианте при проверке Pixelscan все четыре категории были `Clear`.
Это раскрывает нативное значение памяти, а не маскирует его. Поддерживаются также
значения памяти 0.25, 0.5, 1, 2, 4, 8, 16 и 32.

Для HTTP действует профиль TLS/HTTP `impersonate="chrome"` из curl и выбранный язык.
Версия этого профиля может отличаться от установленного Chromium. Cookie-перенос не делает
транспорты одинаковыми. Часовой пояс нужно согласовывать с регионом прокси самостоятельно.

## Cookies между транспортами

```python
with Browser() as browser:
    with browser.open("https://example.com") as page:
        browser.sync_cookies("to_http")
        response = browser.get("https://example.com")
        # browser.sync_cookies("to_browser") — обратное направление
```

Cookies изначально раздельные. Явный перенос сохраняет domain/path/secure/expires/HttpOnly/SameSite
по доступным данным. Это слияние: удаление в одном транспорте не удаляет cookie в другом.
Partitioned cookies пропускаются; localStorage, IndexedDB и sessionStorage не копируются.
Сайт может привязать сессию к конкретному клиенту.

## Состояние браузерной сессии

`browser.save_storage_state(path)` атомарно сохраняет JSON с cookies Chromium и
localStorage/sessionStorage **уже открытых HTTP(S) origin**. `load_storage_state(path)`
явно сливает данные в текущий контекст; HTTP cookie jar не меняется.
Оба метода доступны в синхронном и асинхронном API и требуют запущенного Chromium.
Они не открывают страницы, не делают навигаций и не добавляют init scripts/Runtime events.

```python
from easybrowser import Browser

with Browser(privacy=True, seed="identity-001") as browser:
    with browser.open("https://example.com") as page:
        browser.save_storage_state("state.json")
        browser.load_storage_state("state.json")
```

На каждый сохранённый origin должна быть открыта ровно одна вкладка: sessionStorage
принадлежит вкладке. Отсутствующие/неоднозначные origin и неверная структура файла
отклоняются до записи. Восстановление не транзакционно при последующем сбое CDP;
завершите параллельные навигации перед вызовом. Может понадобиться явный `page.goto(page.url)`,
если приложение уже прочитало старое состояние. Сами записи могут создавать обычные
storage-события. IndexedDB, iframe storage и partitioned cookies не включены; пропуски
partitioned cookies считаются в результате. Для cookie-only снимка можно закрыть страницы,
оставив движок работающим. JSON содержит данные сессии — храните его как приватный файл.

## CLI и диагностика

```powershell
uv run easybrowser doctor
uv run easybrowser profile --seed demo
uv run easybrowser fetch https://example.com --selector p
uv run easybrowser render https://example.com --privacy --selector title
uv run easybrowser render https://example.com --extended-privacy --selector title
uv run easybrowser render https://example.com --all-resources --screenshot page.png
uv run easybrowser render https://example.com --temp-dir D:\browser-temp --keep-data
uv run python examples/google_search.py "Python official documentation"
```

Пример Google делает обычный поиск и сообщает о проверке; автоматического решения CAPTCHA нет.
Каждый Chromium использует отдельную временную папку. Личный профиль не читается.
При нормальном закрытии папка удаляется; при аварийном завершении самого Python уборка
не гарантируется. Chromium sandbox и проверка TLS-сертификатов не отключаются.

## Проверки и скорость

```powershell
uv sync --group dev
uv run pytest -q
uv run ruff check src tests examples benchmarks
uv run python benchmarks/benchmark.py --output output/benchmark.json
uv run python benchmarks/scaling.py --sessions 100 --processes 2 --max-pages 8
uv run python benchmarks/scaling.py --sessions 100 --processes 2 --max-pages 8 --workers
uv run python benchmarks/worker_probe.py --extended --output output/worker-extended.json
uv run python benchmarks/probe_browser.py --output output/pixelscan.json
uv run python benchmarks/probe_browser.py --native-memory --output output/pixelscan-native.json
uv run python examples/turnstile.py --output output/turnstile.json
uv build
```

Тесты используют локальный сайт, локальные прокси и локально отданный макет checkbox,
без запросов к Google/Cloudflare. Отдельный пример `examples/turnstile.py` обращается к демосайту.
Проверяются обрыв и молчание прокси, отсутствие прямого fallback, отказ транспорта,
авария корневого процесса, отмена закрытия и изоляция соседних контекстов.
Браузерные тесты пропускаются, если Chromium не установлен. Бенчмарк сравнивает прямой curl,
синхронный HTTP API, пакет запросов и переходы в повторно используемой вкладке.
Отдельно измеряется запуск Chromium. Это маленький HTML на loopback с прогретыми соединениями,
а не прогноз скорости реальных сайтов. В сети время JavaScript/layout/загрузки может
многократно превышать стоимость API.

`scaling.py` использует `psutil` из dev-зависимостей; в runtime пакета он не требуется.
`probe_browser.py` явно посещает указанный сайт (по умолчанию Pixelscan), сохраняет JSON/PNG.
`--runtime-events` предназначен только для воспроизведения отличия с `Runtime.enable`.
Это отдельная диагностика, а не часть автоматических тестов.

## Документация используемых технологий

- [curl_cffi](https://curl-cffi.readthedocs.io/en/latest/quick_start.html)
- [Chrome DevTools Protocol](https://chromedevtools.github.io/devtools-protocol/)
- [CDP Emulation](https://chromedevtools.github.io/devtools-protocol/tot/Emulation/)
- [websockets asyncio client](https://websockets.readthedocs.io/en/stable/reference/asyncio/client.html)
