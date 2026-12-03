# BrowserToolsServer на EasyBrowser

MCP-сервер управляет настоящим Chromium через локальную библиотеку из соседней папки `NewEngineBrowser`. Поддерживает 41 инструмент из `OldMCPBrowser/server.py` и `OldMCPBrowser/web_server.py`. Рабочие файлы сервера находятся в `NewMCPBrowser`.

## Подключение по stdio

Требуются Python 3.11 или новее, `uv` и установленный Chrome, Chromium или Edge. Держите папки `NewMCPBrowser` и `NewEngineBrowser` рядом. Из корня проекта установите зависимости.

```powershell
uv sync --directory .\NewMCPBrowser --frozen
```

Для клиента с JSON-конфигурацией MCP добавьте запись в `mcpServers`. Здесь указаны абсолютные пути для текущей машины. Если в клиенте уже есть запись старого сервера, можно сохранить её имя и заменить команду запуска.

```json
{
  "mcpServers": {
    "browser": {
      "command": "C:/tools/browser-mcp/.venv/Scripts/python.exe",
      "args": ["C:/tools/browser-mcp/server.py"]
    }
  }
}
```

Для проверки вызовите `browser_init(headless=true)`, затем `browser_navigate(url="https://example.org")` и `browser_get_interactive_elements()`. Селекторы из ответа можно сразу передавать в `browser_click` и `browser_type`. Без явного `browser_init` первый инструмент работы со страницей открывает браузер с видимым окном.

## Подключение по HTTP

Из корня проекта запустите веб-версию.

```powershell
uv run --directory .\NewMCPBrowser --frozen python web_server.py
```

В клиенте выберите транспорт **Streamable HTTP** и адрес `http://127.0.0.1:8000/sse`. Порт задаётся аргументом `--port`. Каждый клиент получает свою сессию браузера и временный профиль. `browser_close` и штатное отключение MCP-клиента освобождают процессы браузера. При аварийном завершении Chromium следующий вызов открывает чистый профиль с прежними настройками.

## Браузер и файлы

- `browser_init` принимает прокси, тайм-аут в секундах, пути к распакованным расширениям через запятую, `load_mode` (`normal`, `eager`, `none`) и шаблоны блокировки URL в `load_filter`. Для прокси поддерживаются HTTP(S), включая авторизацию, и SOCKS5 без авторизации для Chromium.
- Движок сам находит браузер. Чтобы выбрать конкретную сборку, задайте переменную окружения `EASYBROWSER_EXECUTABLE` с полным путём к её исполняемому файлу. Загрузка распакованных расширений проверена на установленном Chrome 156. Комплектный браузер 138 отклоняет такую загрузку.
- Сетевой журнал основного документа включается до навигации через `browser_navigate(use_network=true)`. Для наблюдения за последующими действиями вызовите `browser_network_list`. Подробности и тело ответа доступны по `id` через `browser_network_get`.
- Инструменты принимают CSS, XPath и сокращённые селекторы старого сервера, например `text=Войти`, `tag:input@name=email` и `@id=submit`. Для однозначного выбора синтаксиса используйте префикс `css:` или `xpath:`.
- Для работы с iframe выберите путь из `browser_list_frames` с помощью `browser_switch_frame`. Пустой путь возвращает к основной странице. `get_page_screenshot(full_page=true)` снимает документ целиком на верхнем уровне. В выбранном iframe снимается его видимая область.
- При открытии ручного `alert`, `confirm` или `prompt` текущий вызов может вернуть `status="dialog"`. Получите текст через `browser_dialog_status` и ответьте через `browser_handle_alert`. Автоматическая политика задаётся отдельно для каждой вкладки.
- Инструменты возвращают абсолютные пути к файлам. Снимки помещаются в `screenshots`, загрузки — в общий каталог `downloads` внутри `NewMCPBrowser`. Переменная окружения `BROWSER_MCP_DATA_DIR` задаёт другой базовый каталог.

## Проверка

```powershell
uv run --directory .\NewMCPBrowser --frozen python -m pytest -q
```

Тесты сравнивают схемы инструментов с обоими исходными серверами и выполняют вызовы через MCP SDK на локальных страницах в headless Chromium. Они проверяют эффекты действий в DOM, содержимое скачанных файлов, сетевые ответы, разделение HTTP-сессий и освобождение процессов.
