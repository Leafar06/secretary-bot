"""Issue a local panel login code inside the app container."""

if __name__ == "__main__":
    from backend.server import DATA
    from backend.storage import Store
    store = Store(DATA)
    try:
        print("One-time login code (5 min):", store.access.issue())
    finally:
        store.db.close()
