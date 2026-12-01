"""Makes a demo database from the public Enron data, so the app and the command line can be tried without Gmail.

Usage: python3 make_demo_db.py [out.db]        (default: demo.db)
Builds enron_eval.db from ../eval/data/processed/ first if it is missing, then copies it to out.db and marks the
emails as mail from Gmail, which is what the inbox looks for. Your own mail and enron_eval.db are not touched.
"""
import os, shutil, sqlite3, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    """Build the demo database from the Enron evaluation data."""
    out = sys.argv[1] if len(sys.argv) > 1 else "demo.db"
    base = os.path.join(HERE, "enron_eval.db")
    if not os.path.exists(base):
        proc = os.path.join(HERE, "..", "eval", "data", "processed")
        print("Building enron_eval.db from", proc)
        subprocess.run([sys.executable, os.path.join(HERE, "build_eval_db.py"),
                        os.path.join(proc, "messages.jsonl"), os.path.join(proc, "contacts.jsonl"), base], check=True, cwd=HERE)
    if os.path.exists(out):
        sys.exit(out + " already exists. Delete it first if you want a fresh copy.")
    shutil.copy(base, out)
    con = sqlite3.connect(out)
    con.execute("UPDATE emails SET source='gmail'")
    con.commit()
    print("Demo database ready:", out)


if __name__ == "__main__":
    main()
