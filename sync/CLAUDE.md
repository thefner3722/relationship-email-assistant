# Email assistant: notes for Claude Code

This is Thomas's relationship email assistant (CIS 5980 capstone). Be plain and short. He is easily overloaded: one change at a time, no jargon.

- The whole screen is `page.html` (HTML, CSS and JavaScript in one file). Edit it, then Thomas refreshes the browser. No restart needed.
- The Python server is `webapp.py`. Python changes need a restart (Ctrl+C, then `python3 launcher.py`).
- NEVER add anything that sends email. The app only saves drafts to Gmail. A test checks the code has no send call.
- After changes run: `python3 test_webapp.py` and `python3 test_webapp_browser.py`. Both must pass.
- Design direction (agreed): minimal; left folder tree with subfolders (Contacts is a folder, automated senders hidden); email list; thread with the reply box under it; the assistant writes drafts in its chat with a "Use this draft" button; context is hidden behind a small "Based on ..." link per draft that opens a pop-over (it must not replace the thread view).
