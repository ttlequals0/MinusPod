"""Shared fixtures for the AdSieve submit tests: a real database, an Acme sponsor and own and AdSieve rows."""
import json

import community_consent
import secrets_crypto
from database import Database
from utils.pattern_edit import edit_hash

INSTANCE_ID = 'ab' * 32
PARENT_ID = '0b6e5c1a-7d34-4f1e-9a52-3c8d1e6f7a40'
TEXT = ('This episode is brought to you by Acme. Acme makes office supplies simple: order online, get free '
        'delivery in two days, and save fifteen percent on your first order. Go to acme.example slash show and '
        'use code SHOW at checkout. That is acme.example slash show.')
EDITED = ('This episode is brought to you by Acme. Acme makes office supplies simple: order online, get free '
          'delivery in two days, and save twenty percent on your first order, plus a free desk lamp for new '
          'customers this month. Go to acme.example slash show and use code SHOW at checkout. That is acme.example slash show.')
OTHER = ('Our friends at Acme are back. Acme sells staplers, pens and paper by the box, with next day shipping '
         'on every order over fifty dollars. Visit acme.example slash deal now and enter the code PAPER.')


def make_db(tmp_path, monkeypatch, consent='contribute', tag='submit'):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', f'test-pass-{tag}')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    if consent == 'contribute':
        community_consent.store_instance_id(db, INSTANCE_ID)
    db.set_setting('community_consent', consent, is_default=False)
    return db


def close_db():
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


def sponsor_id(db):
    row = db.get_known_sponsor_by_name('Acme')
    return row['id'] if row else db.create_known_sponsor('Acme', tags=['universal'])


def own_row(db, text=TEXT, **kwargs):
    kwargs.setdefault('source_language', 'en')
    kwargs.setdefault('scope', 'global')
    return db.create_ad_pattern(text_template=text, sponsor_id=sponsor_id(db), **kwargs)


def adsieve_row(db, text=TEXT, community_id=PARENT_ID, synced=True, **kwargs):
    """A synced AdSieve row; with `synced` its marker matches `text` as the server's version."""
    pid = db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sponsor_id(db), source='community',
                               community_id=community_id, source_language='en', **kwargs)
    if synced:
        db.update_ad_pattern(pid, community_synced_hash=edit_hash({'text_template': text}),
                             community_synced_sponsor='Acme', community_synced_language='en',
                             community_synced_text=text)
    return pid


def edit_row(db, pid, text=EDITED):
    db.update_ad_pattern(pid, text_template=text, protected_from_sync=1)


def outbox_bodies(db):
    return [json.loads(r['body']) for r in db.list_outbox()]
