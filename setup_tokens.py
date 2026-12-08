"""Run this ONCE on your own computer to log in to Garmin and get a token string.

    python setup_tokens.py

It asks for your Garmin email, password and (if you use it) the MFA code,
then prints a token blob. Paste that blob into your host as GARMINTOKENS.
Your password is never stored anywhere; only the tokens are.
"""
import getpass

from garminconnect import Garmin

email = input("Garmin email: ").strip()
password = getpass.getpass("Garmin password: ")
g = Garmin(email, password, prompt_mfa=lambda: input("MFA code: ").strip())
g.login()
print("\nLogged in as:", g.get_full_name())
print("\n===== GARMINTOKENS (copy everything on the next line) =====\n")
print(g.client.dumps())
