"""Yeeps mobile app sign-in: link with the 4-digit code shown in the headset.

The official flow (seen in the Blaze relay, which signs in the same way):
  1. The headset shows the account's mobileCode (a 4-digit code).
  2. The app calls POST /mobileLinkAccount {oculusID, mobileCode, ...} and gets
     {data: {accountID, mobilePassword}}.
  3. It calls POST /mobileLogIntoAccount {accountID, mobilePassword, mobileID,
     propertiesToGet, ...} and gets the account like a headset login.
  4. Later calls go through the Lambda dispatcher g2_mobileInvokeFunction with
     {accountID, gameSessionID, mobilePassword, functionName, ...}.

Here the code is made per account, served only in that account's own headset
login, and replaced after each successful link, so it works once. Mobile
passwords are stored hashed (the newest 3 per account). Wrong codes are
limited per account: 5 tries, then 15 minutes of OUT_OF_ATTEMPTS.
"""
import hashlib
import hmac
import os
import re
import secrets
import time

from services.db import accounts

MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
KEEP_PASSWORDS = 3
ENABLED = (os.getenv("MOBILE_APP") or "1").strip() != "0"


def _hash(password: str) -> str:
    return hashlib.sha256(("trassengine-mobile|" + password).encode()).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(9000) + 1000}"


async def code_for(account_id: str) -> str:
    """This account's current link code (made on first use)."""
    doc = await accounts.find_one({"accountID": account_id}, {"_id": 0, "mobileCode": 1})
    code = str((doc or {}).get("mobileCode") or "")
    if not re.fullmatch(r"\d{4}", code) or code == "0000":
        code = _new_code()
        await accounts.update_one({"accountID": account_id}, {"$set": {"mobileCode": code}})
    return code


def _error(err_type: str, status: int = 400) -> dict:
    return {"_status": status, "err_type": err_type}


async def _find_by_name(name: str) -> dict | None:
    name = (name or "").strip()
    if not name or len(name) > 64:
        return None
    fields = {"_id": 0, "accountID": 1, "mobileCode": 1, "mobileLinkFailCount": 1,
              "mobileLoginFailTimestamp": 1, "adminBlocked": 1, "isPermabanned": 1}
    for query in ({"oculusID": name}, {"accountID": name},
                  {"displayName": {"$regex": "^" + re.escape(name) + "$", "$options": "i"}}):
        doc = await accounts.find_one(query, fields)
        if doc:
            return doc
    return None


async def link(body: dict) -> dict:
    """/mobileLinkAccount. Returns {"data": {...}} or an error dict with _status."""
    if not ENABLED:
        return _error("MOBILE_DISABLED", 403)
    code = str(body.get("mobileCode") or "").strip()
    account = await _find_by_name(str(body.get("oculusID") or ""))
    if account is None:
        return _error("NO_ACCOUNT_FOUND")
    account_id = account["accountID"]
    now = time.time()
    fails = int(account.get("mobileLinkFailCount") or 0)
    locked_at = float(account.get("mobileLoginFailTimestamp") or 0) if str(
        account.get("mobileLoginFailTimestamp") or "").replace(".", "").isdigit() else 0.0
    if fails >= MAX_FAILS and now - locked_at < LOCK_SECONDS:
        return _error("OUT_OF_ATTEMPTS", 429)
    if fails >= MAX_FAILS:
        fails = 0
    stored = str(account.get("mobileCode") or "")
    if not re.fullmatch(r"\d{4}", code) or not re.fullmatch(r"\d{4}", stored) \
            or stored == "0000" or not hmac.compare_digest(code, stored):
        fails += 1
        await accounts.update_one({"accountID": account_id}, {"$set": {
            "mobileLinkFailCount": fails, "mobileLoginFailTimestamp": str(now)}})
        if fails >= MAX_FAILS:
            return _error("OUT_OF_ATTEMPTS", 429)
        if fails == MAX_FAILS - 1:
            return _error("FINAL_ATTEMPTS_1")
        return _error("INCORRECT_CODE")
    if account.get("adminBlocked") or account.get("isPermabanned"):
        return _error("BANNED", 403)
    password = secrets.token_urlsafe(24)
    doc = await accounts.find_one({"accountID": account_id}, {"_id": 0, "mobilePasswordHashes": 1})
    hashes = ([_hash(password)] + list((doc or {}).get("mobilePasswordHashes") or []))[:KEEP_PASSWORDS]
    await accounts.update_one({"accountID": account_id}, {"$set": {
        "mobilePasswordHashes": hashes, "mobileLinkFailCount": 0, "mobileCode": _new_code(),
        "mobileLinkVersion": int(body.get("linkVersion") or 0)}})
    print(f"[mobile] linked a phone to {account_id}")
    return {"data": {"accountID": account_id, "mobilePassword": password, "success": 1}}


async def verify(account_id: str, password: str) -> bool:
    if not ENABLED or not account_id or not password:
        return False
    doc = await accounts.find_one({"accountID": account_id}, {"_id": 0, "mobilePasswordHashes": 1})
    digest = _hash(str(password))
    return any(hmac.compare_digest(digest, h) for h in (doc or {}).get("mobilePasswordHashes") or [])


async def login(body: dict) -> dict:
    """/mobileLogIntoAccount: a normal account login once the password checks out."""
    account_id = str(body.get("accountID") or "")
    if not await verify(account_id, str(body.get("mobilePassword") or "")):
        return _error("INVALID_CREDENTIALS", 403)
    from handlers.login import handle_login
    login_body = {k: v for k, v in body.items() if k not in ("oculusID",)}
    login_body["_mobileVerified"] = True
    result = await handle_login(login_body)
    print(f"[mobile] phone login {account_id}")
    return result


async def revoke(account_id: str) -> None:
    """Sign every phone out of this account (control panel)."""
    await accounts.update_one({"accountID": account_id}, {"$unset": {"mobilePasswordHashes": ""},
                                                          "$set": {"mobileCode": _new_code()}})
