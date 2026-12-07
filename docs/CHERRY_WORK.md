# Cherry Work

Select **Cherry · Work**, choose a folder and a model, and describe the result you want. In a regular chat, start with `/worknow`. In Converse, say “Cherry, work now” followed by the task. Review the folders, model and permissions in the confirmation window.

Try a small task in an empty folder first.

> Create notes.txt with a three-item packing list. Make a copy called packing.txt in a folder named archive. Tell me where both files are.

## While Cherry works

- Expand **Work activity** for recent actions and checklist updates. A short task may skip the checklist.
- Type a correction in the same chat and press **Add direction**. Cherry checks directions between steps and discards a pending model response based on earlier directions. An action already underway can finish. A correction does not grant access to new folders.
- Use **Stop** to interrupt. Select **Resume task** on an interrupted reply or in Work mode to continue from saved progress. Review the selected model and the original folders before approving. To resume with another model, choose it in Work mode first.
- Use **Instructions…** for reusable workspace preferences. Enable workspace context to include them. Workspace notes also require workspace memory. A direction applies to the current task.

## Checking the result

**Task plan** shows the checklist and corrections. **Work details** shows file paths, backups and test output. **References** distinguishes search results from pages read. Check the original page for decisions that depend on the source's date or accuracy.

Cherry compares recorded files with their saved hashes, reopens generated documents and images, and checks for missing named outputs and unsupported completion claims. These checks cannot establish whether the contents fully satisfy a request.

For code changes, Cherry runs detected pytest and Node test suites. Where no suite is found, it can check Python and JavaScript syntax. A syntax check leaves behavior unverified. Only approve work in projects you trust. Project tests run with your computer account's permissions.

**Undo file changes** previews the exact edits and transfers to reverse. Cherry checks the current files and original backups again before restoring them. If a file changed afterward, Cherry stops the undo to protect that edit. Separate exports, app launches, package installations and external effects are outside undo.

## Computer access and privacy

Cherry can copy files into unused paths, request approval to move or delete files, open registered Windows apps and documents, and select files in Explorer. It can inspect public page links and form labels and ask to open a site's public search URL. It has no general control of signed-in browser sessions. A Windows launch receipt confirms the request was accepted.

To inspect your screen, request a screen check with an enabled vision model and the vision plugin. Hide sensitive content before approving the one-time capture of the primary screen. The named provider receives the image. Cherry keeps the image in memory for that request and may retain the text observations in task progress.

Work in a regular chat saves recovery data in the workspace's `work_tasks` folder. This can include recent tool results while a task is interrupted. Completion clears the working message history from the checkpoint. The chat, task summary, files and recovery backups remain. Temporary chat is a separate text-only window.

For independent drafts, open **Cherry Work…**, choose several models and select **Compare and improve**. Up to three workers run at once. They review the drafts, and one executor handles changes. **Check models** tests the selected models with temporary files and makes provider requests.

In Local only mode, Ollama starts short text-file tasks with a smaller set of instructions. The model can ask for the full tool list. For these short actions, Cherry requests that Qwen 3.5 skip extended reasoning and retries without that setting if the provider rejects it. This leaves ordinary chat settings unchanged.
