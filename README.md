# cherry_ai (Beta)

This project was built with help from ChatGPT Codex.

Cherry is a Windows desktop AI workspace. You can ask questions about your documents, talk through a shared screen, draft a cover letter for a saved job, or review code changes before applying them. For chat, choose a cloud provider or a configured local model.

## What Cherry can do

- Chat with cloud or local models, with preferred models and fallback routing.
- Organize chats by workspace and retrieve information from documents, saved passages and reusable AI notes.
- Run folder-based tasks in Cherry Work, including code edits, job searches, document exports and video subtitles.
- Choose separate agentic models, or compare work from multiple models in a task.
- Transcribe audio, analyze supported video and media links, use live voice, or record desktop audio.
- Search jobs, draft CVs and cover letters, edit GitHub files, and work with Thunderbird email and calendar.

Cherry is a Windows desktop application. It must remain running for background tasks and integrations to continue.

## Finding your way around

The left sidebar groups chats under **Workspaces**. Each workspace shows up to four chats initially; choose **Show more** to expand the list. Scroll the sidebar to reach additional workspaces and **Recent chats** across workspaces.

| Menu | What you will find |
| --- | --- |
| **File** | Documents, workspace actions and file operations |
| **Edit** | Clipboard and chat actions |
| **Functions** | Response settings, memory, models, display and source preview |
| **Tools** | Cherry Work, Jobs, Audio, GitHub and other enabled tools |

Select the normal chat model beside **Send**. **Chat models…** manages preferred chat models. For agent tasks, open **Tools → Cherry Work → Agentic models → Manage agentic models…**, or **Functions → Agentic models…**. These preferences apply to Work, Worknow and code previews when the source is **Cherry models**. Preview is available under **Functions → Preview sources…**.

Type `/list` in chat to see the available commands and short explanations. Tools depend on the enabled plugins.

## Install on Windows

1. Install Python 3.10–3.13. The installer creates a project-local `.venv`, installs `requirements.txt`, creates missing runtime settings from the examples, and downloads the default English and German Piper voices into `ai_workspace_data/voices/`.
2. Clone the repository and open its folder in PowerShell:

   ```powershell
   git clone https://github.com/Yotizf/cherry_ai.git
   cd cherry_ai
   ```

   If you already have the project, open PowerShell in that folder instead. Run the installer:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```

3. Add API keys to the root `key.env`. It is ignored by Git. Local Ollama needs no API key. Cherry connects to `http://127.0.0.1:11434/v1`. Use the exact model tag from `ollama list` in Cherry’s Models settings.
4. Start Cherry using the command printed by the installer, or run:

   ```powershell
   .\.venv\Scripts\python.exe .\ai_workspace_voice.py
   ```

The local speech-to-text model is downloaded the first time you select local transcription. The default configuration uses Groq for transcription, so add `GROQ_API_KEY` if you want that option. **Live** connects directly to Google's Gemini Live API for streaming microphone input and generated audio; it requires `GEMINI_API_KEY`, internet access, and uses Google's API limits and billing. It is separate from the selected chat model and does not run Cherry's model routing, tools or per-turn document retrieval.

## API keys

`config/key.env.example` lists environment-variable names used by the included providers and optional integrations, with empty values. The installer copies it to the ignored root file `key.env` if that file does not exist. Fill only the services you use. Never commit the real key file. If a key was previously pushed, revoke and replace it.

Cloud model calls send submitted prompts to the selected provider. This can include document excerpts, a CV, job postings or attached files. Review provider and routing settings before sending sensitive material.

## Chat, voice, and screen sharing

On Windows, closing Cherry's main window keeps the app running in the notification area. Click its cherry icon (sometimes under **Show hidden icons**) to reopen it, or right-click and choose **Quit Cherry** to exit. Disable **Functions → Response settings → Keep Cherry in tray when closed** to make the close button exit again. Enable **Notify when a reply is ready** for background text-chat notifications.

Choose **Google** (default) or **Groq** beside **Live**, then click **Live**. Google streams native audio through Gemini Live. Groq Live uses Groq transcription and streamed chat replies with Cherry’s local speaking voice. You can speak over a reply to interrupt it. Groq needs `GROQ_API_KEY` in `key.env`. Selecting a Groq model in the chat model picker also selects that model for Groq Live. **Share screen** and **Call assist** use Gemini.

Call assist works across desktop and browser calling apps. It takes audio directly from Windows playback. Your microphone stays with your calling app. Any other sound routed to the selected playback device, including microphone monitoring, is also audible to Cherry.

For a local audio recording, click **Record MP3**, choose a filename, and continue using Cherry or minimize it. Click **Stop MP3** to save. This captures playback from the default Windows speakers or headphones without screen capture, transcription, or an API connection.

Use `/media <URL>` or **Audio tasks → Media link…** to analyze linked media. Direct audio and video downloads (up to 250 MiB) are kept in the workspace's `audio/downloads` folder and queued for speech transcription. For visual analysis, select the downloaded video and click **Analyze video…**. Public YouTube video links go directly to Gemini after confirmation. Media links require network access.

On Windows, choose **Call assist** and set your calling app to the default Windows speakers or headphones. Gemini Live transcribes the caller. After a pause, Cherry sends the transcript, your directions and the latest primary-screen image to Gemini Flash to draft a reply. The suggested answer appears silently in the floating window. Type a direction such as “Answer in professional German” and press **Enter** to guide replies during this call, or “Shorten that answer” to revise the latest draft. Drag the window edges or use **+** and **−** to resize it. Click **End** or close the window to release the audio device and end screen sharing. When capture stops, choose **Screen + audio (MP4)**, **Audio only (MP3)**, or **Discard**. The video includes the whole Windows desktop. Both formats use the default playback audio. Cherry removes the temporary recording after export or discard and keeps call transcripts out of chat history.

Choose **Temporary chat** under **New chat** for a text conversation that stays out of Cherry’s local history and memory. You can ask follow-up questions until you close the temporary window. Cloud providers may retain requests. Select **Local only** to use a local model.

Click **Share screen** beside **Live** to share the primary display and microphone with Gemini Live. Ask a question about the visible content, such as “What would you ask me about this slide in a mock interview?” Cherry sends at most one JPEG frame per second and keeps the frames in memory. Spoken turns appear in the current chat history. **Stop sharing** ends both screen and microphone streaming. This requires `GEMINI_API_KEY`, internet access, and cloud routing.

In **Tools → Audio and voice → Quick talk**, start speaking during Cherry’s answer to interrupt playback and give your next instruction. Headphones help the microphone distinguish your voice from Cherry’s. For ordinary **Converse**, interruption follows the **Voice...** setting. In the main chat you can also type a follow-up during generation and press **Enter** or click **Interrupt & send**. Cherry stops the current reply and sends the follow-up in the same chat.

## Job search and cover letters

Open **Tools → Jobs** to search for roles that match your CV. Select a result and open **Cover letter → Draft cover letter**. You can name an experience to emphasize for that role. Cherry uses your CV and the saved posting to draft the letter, then shows the draft and its fact-check notes together. Review the claims before sending an application.

Choose **Prepare documents** when you want both a tailored CV and a letter. To shortlist roles first, leave **Also write tailored CV and cover letter** unchecked during the search.

## GitHub editing

To edit a GitHub file directly, open **Tools → GitHub…** or enter `/github owner/repo` in chat. In **Add token...**, use a token with **Contents → Read and write** for that repository. Load the files, double-click a text file, then edit it yourself or enter an instruction and choose **Edit file with Cerry**. **New file...** lets you enter a repository path. Choose **Use loaded branch** to commit directly there, or enter a working branch name. For the default branch, also select **Allow commits to the default branch**. Select **Commit changes...**, enter a commit message, review the diff, and select **Commit to GitHub**. GitHub branch protection rules still apply.

## Workspace documents

Cherry keeps a local SQLite document memory in each workspace. Opening a workspace makes its saved index available and starts a background check for added, changed, and removed files. Searching this index uses no model tokens. Naming a file in a question narrows retrieval to that document.

In **File → Documents**, select an included file and choose **Ask a question** to use passage search, or **Review whole document** to review every extractable section. A new review uses your configured model routing. Repeating the same instructions on the same indexed content reopens the saved review. After editing a file, let the background check finish or click **Re-scan**.

For reusable AI notes, choose **Re-scan → Thorough → Start scan**. Cherry reviews included workspace documents in the background and saves the notes in that workspace. Later replies can use the notes alongside relevant original passages. Repeat the Thorough scan after adding or editing documents. Cherry reuses notes for unchanged content. Choose **Index passages** for a scan without model calls.

## Thunderbird email and calendar

**Mailbox search.** Open Cherry commands and ask “Find my Ryanair booking emails and prepare an event for each flight.” You can also start in the Cherry app with `/email`. Mailbox requests open in Thunderbird for search and review. Cherry searches on demand across available accounts or just inbox folders, and previews up to four messages in quick mode. For flight requests it prioritizes booking confirmations. Choose Thorough mailbox search to scan all matches and read the newest twelve. Expand **Mailbox search results** to see the count and subjects. Search results use your selected model. Choose Local only for on-device processing. Email sending stays manual.

**Cherry commands tab.** Select one or more messages in a mail folder and click **Cherry commands** on Thunderbird’s main toolbar. The tab shows the selection before you ask. Try “Summarize these emails and create tasks for the deadlines” or “Make a calendar event from the meeting invitation.” You can also uncheck the messages and enter a standalone calendar command. Review each proposed event or task, click its import button, then choose a calendar in Thunderbird. For tasks, choose a calendar that supports to-do items. To change the selection, return to the mail folder, select the messages and click **Cherry commands** again.

**Cherry inside Thunderbird.** Keep Cherry running and click **Cherry** in the message toolbar to translate, explain, draft a reply, or prepare a calendar event from the displayed message. Enter optional directions and click **Ask Cherry**. In the compose toolbar, **Cherry** can polish or translate the current draft. Review the result before applying it. For HTML drafts you can copy the revised text into the editor to preserve the original formatting. Requests use the selected Cherry model and routing settings. A cloud model receives the message text when you click Ask Cherry. Use Local only in Cherry for on-device processing.

Install the paired add-on package using the steps below, including when upgrading an earlier installation. The add-on requests access to read messages and work with drafts. Sending remains manual.

Type `/email` and describe what you want to do. Cherry uses the model selected in the app and respects the existing routing settings. For example, “Add a team meeting to my Personal calendar at 18:00” opens an editable event and asks for the missing date. **Open event in Thunderbird** starts Thunderbird's calendar import. Choose the destination calendar there and finish the import. Times use the calendar's local time. Calendar import works independently of the mail add-on.

“Write a polite email in German asking for an appointment” opens the draft editor. Enter the recipient yourself or leave it blank. You can also ask for a translation, summary, or explanation of a message pasted into the request.

For the first save, choose **Set up Thunderbird add-on**. In Thunderbird 153 or later, open **Add-ons and Themes**, choose **Install Add-on From File** from the gear menu, and select **Cherry-Drafts.xpi** in the folder Cherry opened. The package is paired with this Cherry installation. Keep it private.

Keep Thunderbird open and click **Save to Thunderbird Drafts** in Cherry. Thunderbird saves the message in the default identity's Drafts folder. Open it there to edit or send manually. The add-on can read selected or searched messages and work with drafts; it does not send emails automatically.

## Project layout

- `ai_workspace_voice.py` starts the application.
- `core/` contains reusable engines, workspace logic and the plugin loader.
- `plugins/` contains optional Cherry plugins.
- `config/` contains safe example settings used for a first installation.
- `tools/` contains optional diagnostic and maintenance scripts.
- `docs/` contains the plugin catalog and the planned mobile/server boundary.
- `ai_workspace_data/` is created at runtime and stores private settings, plugin configuration, chats, documents, logs and voice models. Keep this folder local.

The runtime plugin list is `ai_workspace_data/plugins.json`. The installer creates it from `config/plugins.example.json` only when it does not already exist, so your current plugin choices are preserved. Other JSON files in `ai_workspace_data/` hold runtime or plugin-specific settings; plugins create their defaults as needed. They are local user configuration, not removed from the project.

See [the plugin catalog](docs/PLUGIN_CATALOG.md) for a feature and dependency map. Use **Backup / Restore...** in Cherry to export runtime data to a ZIP or restore it. Backups omit `key.env`; restore merges files and makes a safety copy first. The local `ai_workspace_data/` folder remains the source of truth.

## Plugins

Plugin source is in `plugins/`. The loader reads the enabled plugin names from `ai_workspace_data/plugins.json`. Its starter list is `config/plugins.example.json`. To enable a plugin, add its module name to the runtime JSON. Additional plugin modules can also be placed in `plugins/`.

Plugins are optional. Review them before enabling advanced integrations. In particular, `cerry_run` executes generated Python or R code with your user permissions; `cerry_outreach` prepares batches of applications and sends CV/job content to the selected model provider. These are not enabled in the starter list.

## Cherry Work

Open **Tools → Cherry Work** or type `/work <task>` to choose a folder and model. Select **Run task** to follow the task in **Progress and results** while you chat. You can close the Work window and reopen it during the same session to see the result. Choose **Preview code edits** to inspect a diff before applying changes. `/worknow <task>` runs in the originating chat after confirmation. In **Converse** or **Quick talk**, say “Cherry, work now” followed by the task. Sending just `/worknow` prepares the next typed or spoken message in that chat.

Each `/work` opens a new task tab with its own progress, stop control, and results. With **Cherry models** as the source, click names under **Allowed models** to add or remove them. Selecting a model enables **Use only selected models**. **First available** tries the selected models from top to bottom and stops if they all fail. Use **Move up** and **Move down** to set the order. The restriction requires at least one selection and applies to retries and later steps of the same task. Turn it off to use preferred routing. With two or more selected models, **Each agent's output** shows independent answers, **Fastest completed output** returns the first successful draft, and **Compare and improve** has the agents review drafts before one model writes the final answer. For requests that change files or generate artifacts, one execution pass carries out the selected solution.

Use `/audio` to queue recordings in the Audio window. Track them under **Transcript (live)** and **Activity**. Panel tasks save transcripts in the workspace. Select a finished recording and choose **Attach to chat** to use it in a message.

- `/worknow Find the top 5 computational biology jobs in Denmark` searches public vacancy pages, ranks matching postings, and includes direct links. Cherry reports how many it could verify.
- `/worknow Make subtitles for each video in "C:\Videos\Lecture recordings" and save them beside the videos` uses the transcription model and spoken language selected in **Audio**. It includes subfolders by default, creates original-language SRT files, and skips existing subtitles. You can also choose the folder in **/work** and say “the selected folder.”
- `/worknow Search the workspace documents for application deadlines and save a table as deadlines.xlsx` combines document search and spreadsheet export. Work can read supported project documents, search included workspace documents and their saved notes, and create PDF, Word and Excel files. With the image plugin enabled it can also save a picture from the configured image provider.

Work can search and read public web pages and create, edit or delete project text files. Original text files are backed up under `ai_workspace_data/local_agent_backups/`. Choose **Local only** to keep model routing local and disable online tools. Otherwise the selected model service may receive source material used in a task. The model source can be Cherry's configured models, Codex CLI (ChatGPT sign-in) or Claude Code. The CLI options require a separate installation and sign-in.

## Python packages

`requirements.txt` installs the main app, common document formats, local speech, image/document ingestion and job-search support. `requirements-optional.txt` lists packages used by specialist plugins and generated scripts. Install only what you need, for example:

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\requirements-optional.txt
```

Some optional features also need external software or model access. OCR through `pytesseract` requires the Tesseract application. Playwright requires browser installation (`python -m playwright install`). Audio diarization has a separate, large dependency file (`requirements-audio-diarization.txt`) because it may require separate model access.

LinkedIn and Indeed search uses `python-jobspy`; review those services' current terms before enabling or using that search source.

## Development

Install the development dependencies:

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\dev_setup.ps1
```

Run the Python tests and lint checks:

```powershell
.\.venv\Scripts\python.exe -m pytest tests
.\.venv\Scripts\ruff.exe check .
```

See [the plugin catalog](docs/PLUGIN_CATALOG.md) for plugin dependencies and [the server architecture notes](docs/SERVER_ARCHITECTURE.md) for the planned mobile/server direction. The current application uses Tkinter; an Android or hosted web client is not included.
