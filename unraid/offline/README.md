# fetchthing for Unraid, offline install

fetchthing searches your own files like the web: notes, configs, manuals, PDFs, Office files, code and zips. It reads the text inside them, including scanned pages. It can only read your files, never change them.

This kit installs it without an internet connection.

## What you need

- Unraid with the array started and Docker turned on (Settings, Docker)
- An Intel or AMD server
- About 1 GB free in Docker's storage, plus some space in `appdata` for the search index
- A share with the files you want to search

Tested on Unraid 7.4.1.

## Install

1. Unpack the zip and copy the `fetchthing-unraid` folder to a share on your server.
2. Open Unraid's terminal (the `>_` icon at the top right) and run this, with your share's name in place of `SHARE`:

   ```
   bash /mnt/user/SHARE/fetchthing-unraid/install.sh
   ```

3. Go to the **Docker** tab, click **Add Container**, and choose **fetchthing** under Template.
4. Fill in two boxes, then click **Apply**:
   - **Files to search:** the share or folder, such as `/mnt/user/documents`. Its folders become the sections you can search in.
   - **Manage password:** choose one. It's asked for on the setup and Manage pages. Searching doesn't need it.
5. On the **Docker** tab, click fetchthing's icon and choose **WebUI**. If your browser asks you to log in, any username works, with the password you just chose.
6. Answer the few questions on the setup page and click **Finish**.
7. Back on the **Docker** tab, turn on **Autostart** for fetchthing, so it comes back when the server restarts.

You can search straight away. Results appear as your files are read, so a big share takes a while.

## Update

Unpack the newer zip, copy it to the server and run the same command as in step 2. Your settings, tags and index are kept. Unraid's own "check for updates" can't see new versions of an offline install.

## Settings

| Setting | Starts as | What it's for |
| --- | --- | --- |
| Files to search | (you choose) | What fetchthing searches. Read-only. |
| Manage password | (you choose) | For the setup and Manage pages |
| Web port | `8085` | Change it if something else uses it |
| App data | `/mnt/user/appdata/fetchthing` | The search index, tags and settings |
| Uploads | `/mnt/user/appdata/fetchthing-uploads` | Files added on fetchthing's own Upload and Scan pages |
| Inbox | `/mnt/user/appdata/fetchthing-inbox` | Files dropped in here are sorted into Uploads |
| AI overview | `0` (off) | `1` adds short answers written by an AI model. Needs your own Ollama server. |
| Ollama address | `http://127.0.0.1:11434` | Only used with AI overview. Use your Ollama server's address, not 127.0.0.1. |
| Minutes between checks | `15` | New files usually show up within seconds. This is the backup check. |

Everything from App data down is under **Show more settings**.

## If something goes wrong

- **"Docker isn't running":** start the array on the Main tab, then set Enable Docker to Yes in Settings, Docker.
- **"a file is damaged":** the copy didn't finish. Copy the zip to the server again.
- **The container won't start:** the port may be in use. Edit the container and choose another Web port.
- **It says there are no files:** check the "Files to search" path. Edit the container to change it.
- **It stops by itself:** it normally starts again on its own and carries on where it was. If it keeps happening, open Unraid's terminal, run `docker inspect -f '{{.State.ExitCode}} {{.State.OOMKilled}}' fetchthing` and send that along with the log. `137` usually means the server ran out of memory.
- **You forgot the password:** edit the container on the Docker tab and type a new one.
- **Anything else:** click fetchthing's icon on the Docker tab, then **Logs**.

## Good to know

- Anyone on your network who can open fetchthing can search the files you gave it. Don't put it on the internet.
- "Hide secrets" on the setup page keeps passwords and keys it recognizes out of search. It can miss some, so leave folders with secrets out where you can.
- To back up, use **Manage**, **Overview**, **Download a backup**. It saves tags, pins and settings, not your documents.

## Remove

On the Docker tab, click fetchthing's icon and choose **Remove**. To delete its index and settings too, delete the three `fetchthing` folders in `appdata`. `fetchthing-uploads` holds any files you added through fetchthing, so check it first. Your own shares aren't touched.
