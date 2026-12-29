"""fetchthing - a tiny self-hosted document search appliance. Run this file to start it.

Original documents are only ever READ. Highlighting happens in the browser
when a document is viewed; nothing is written back to the files.
Uploads go to a separate folder that fetchthing manages (UPLOAD_DIR).

Nothing is imported at the top: the processes that read documents (readers.py) load this file
too, and must not load the whole web app with it.
"""
if __name__ == "__main__":
    import server
    server.main()
