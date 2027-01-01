"""In-memory stand-ins for database.users.UserStore, for offline tests."""

import time


class FakeStore:
    def __init__(self):
        self.users, self.sessions, self.threads, self.events = {}, {}, {}, []

    def create_user(self, email, password_hash):
        if email in self.users:
            return None
        self.users[email] = {"id": len(self.users) + 1, "email": email, "password_hash": password_hash}
        return self.users[email]["id"]

    def find_user(self, email):
        return self.users.get(email)

    def create_session(self, token_hash, user_id, csrf_token, ttl_seconds):
        self.sessions[token_hash] = (user_id, csrf_token, time.time() + ttl_seconds)

    def get_session(self, token_hash):
        user_id, csrf_token, expires = self.sessions.get(token_hash, (None, None, 0))
        if expires <= time.time():
            return None
        email = next(u["email"] for u in self.users.values() if u["id"] == user_id)
        return {"user_id": user_id, "email": email, "csrf_token": csrf_token}

    def delete_session(self, token_hash):
        self.sessions.pop(token_hash, None)

    def count_event(self, bucket, window_seconds):
        self.events.append(bucket)
        return self.events.count(bucket)

    def clear_events(self, bucket):
        self.events = [e for e in self.events if e != bucket]

    def save_thread(self, thread_id, user_id, summary):
        owner, previous = self.threads.get(thread_id, (user_id, {}))
        if owner == user_id:
            self.threads[thread_id] = (user_id, {**previous, **summary})

    def owns_thread(self, thread_id, user_id):
        return self.threads.get(thread_id, (None,))[0] == user_id

    def list_threads(self, user_id, limit):
        rows = [{**s, "thread_id": t} for t, (u, s) in self.threads.items() if u == user_id]
        return rows[::-1][:limit]


class OwnsEverything(FakeStore):
    def owns_thread(self, thread_id, user_id):
        return True

    def count_event(self, bucket, window_seconds):
        return 1
