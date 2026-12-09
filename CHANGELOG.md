# Changelog

## 0.2.0

- **leanpage instead of the bundled engine.** The server now runs on
  [leanpage](https://pypi.org/project/leanpage/) (`leanpage[full]` 0.4.1 or later), the successor of
  easybrowser, installed from PyPI. The `easybrowser` package, its `easybrowser` command and its tests
  (`tests_engine`) are gone from this repository. To pick a browser build, set `LEANPAGE_EXECUTABLE` instead
  of `EASYBROWSER_EXECUTABLE`. Dialogs are still answered by each tab's policy (`manual` by default): the
  server starts leanpage with `dialogs=None`, so leanpage's own default, which accepts every dialog, does not
  apply.
- **Local files stay inside the project.** `file://` pages open only from the folder in `MCP_FILES_BASE_DIR`,
  the folders in `BROWSER_MCP_FILE_ROOTS` (separated as in `PATH`), and the server's own downloads and
  screenshots folders. Folders are not listed. Every `file://` request of a page goes through leanpage's
  `file_filter`: links, frames, images, scripts and styles that point outside those folders fail with
  `ERR_ACCESS_DENIED`. A popup that reaches such a file before the server attaches it, or a tab or frame that
  gets there another way, is closed before any tool reads it, and the call reports it. Downloads are off
  while a local page is open: a control on such a page can point at any file on the computer.
  `browser_upload_file` takes files from the same folders only. Before, every local file could be opened,
  framed, downloaded or uploaded. A client that opens local pages now needs to name its project in
  `MCP_FILES_BASE_DIR`.
