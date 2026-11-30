#!/usr/bin/env python3
"""HotelH9 - backup read-only MySQL + Atlas, encrypted for GitHub Actions artifacts.

Consumes the encryption helpers from backup_to_r2.py already installed in Control 3.
Never uploads plaintext. No credentials are echoed or written to the archive.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone

from backup_to_r2 import cmd_version, decrypt_file, encrypt_file, hash_file, run_backup

REQUIRED = (
    'DB_HOST', 'DB_PORT', 'DB_DATABASE', 'DB_USERNAME', 'DB_PASSWORD',
    'MONGODB_URI', 'MONGODB_DATABASE', 'BACKUP_ENCRYPTION_KEY_B64',
)


def load_config():
    config = {}
    for name in REQUIRED:
        value = os.getenv(name, '').strip()
        if not value:
            raise RuntimeError(f'Falta secreto/variable: {name}')
        config[name] = value
    try:
        port = int(config['DB_PORT'])
        assert 1 <= port <= 65535
    except (ValueError, AssertionError):
        raise RuntimeError('DB_PORT no válido') from None
    try:
        key = base64.b64decode(config['BACKUP_ENCRYPTION_KEY_B64'], validate=True)
    except Exception:
        raise RuntimeError('La clave de cifrado no es Base64 válido') from None
    if len(key) != 32:
        raise RuntimeError('La clave de cifrado debe tener 32 bytes')
    return config, key


def ensure_tools():
    sql_dump = shutil.which('mariadb-dump') or shutil.which('mysqldump')
    mongo_dump = shutil.which('mongodump')
    if not sql_dump or not mongo_dump:
        raise RuntimeError('Faltan mariadb-dump/mysqldump o mongodump')
    # Only tool versions, no env values.
    print('Cliente SQL:', cmd_version(sql_dump))
    print('Cliente MongoDB:', cmd_version(mongo_dump))
    return sql_dump, mongo_dump


def make_sql_dump(sql_program, cfg, out, ca_file=None):
    name = Path(sql_program).name
    args = [sql_program, '--host=' + cfg['DB_HOST'], '--port=' + cfg['DB_PORT'],
            '--user=' + cfg['DB_USERNAME'], '--single-transaction', '--quick',
            '--skip-lock-tables', '--no-tablespaces']
    if name == 'mysqldump':
        args += ['--set-gtid-purged=OFF', '--ssl-mode=VERIFY_CA' if ca_file else '--ssl-mode=REQUIRED']
        if ca_file:
            args += ['--ssl-ca=' + str(ca_file)]
    else:
        args += ['--ssl']
        if ca_file:
            args += ['--ssl-ca=' + str(ca_file), '--ssl-verify-server-cert']
    args.append(cfg['DB_DATABASE'])
    env = dict(os.environ, MYSQL_PWD=cfg['DB_PASSWORD'])
    run_backup(args, out, env=env)


def make_mongo_dump(mongo_program, cfg, out):
    # URI is a GitHub secret and should contain a backup-only user with minimal read rights.
    # GitHub hosted runner is ephemeral, but this URI will appear in its container process argv.
    args = [mongo_program, '--uri', cfg['MONGODB_URI'],
            '--db', cfg['MONGODB_DATABASE'], '--archive', '--gzip']
    run_backup(args, out)


def perform(outdir, cfg, key, sql_program, mongo_program):
    outdir.mkdir(parents=True, exist_ok=True)
    if any(outdir.iterdir()):
        raise RuntimeError('Directorio de salida no vacío; no sobrescribir respaldos')
    # Directory is private to the current action run.
    os.chmod(outdir, 0o700)
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    target = outdir / f'hotelh9-{timestamp}.h9enc'
    with tempfile.TemporaryDirectory(prefix='hotelh9_github_') as working:
        tmp = Path(working)
        mysql_file = tmp / 'mysql.sql'
        mongo_file = tmp / 'mongo.archive.gz'
        ca_file = None
        ca_value = os.getenv('MYSQL_SSL_CA_B64', '').strip()
        if ca_value:
            try:
                ca_data = base64.b64decode(ca_value, validate=True)
            except Exception:
                raise RuntimeError('MYSQL_SSL_CA_B64 no es Base64 válido') from None
            if b'BEGIN CERTIFICATE' not in ca_data:
                raise RuntimeError('MYSQL_SSL_CA_B64 no contiene un certificado PEM')
            ca_file = tmp / 'aiven-ca.pem'
            ca_file.write_bytes(ca_data)
            os.chmod(ca_file, 0o600)
        else:
            print('AVISO: TLS SQL cifrado, sin verificación explícita de CA; configurar MYSQL_SSL_CA_B64 para validación del servidor.')
        print('1/4 Exportando MySQL Aiven')
        make_sql_dump(sql_program, cfg, mysql_file, ca_file)
        print('2/4 Exportando MongoDB Atlas')
        make_mongo_dump(mongo_program, cfg, mongo_file)
        manifest = {
            'proyecto': 'HotelH9',
            'fecha_utc': timestamp,
            'bases': {'mysql': cfg['DB_DATABASE'], 'mongodb': cfg['MONGODB_DATABASE']},
            'ficheros': {
                'mysql.sql': {'sha256': hash_file(mysql_file), 'bytes': mysql_file.stat().st_size},
                'mongo.archive.gz': {'sha256': hash_file(mongo_file), 'bytes': mongo_file.stat().st_size}
            },
            'advertencia': 'Probar restauración exclusivamente en bases temporales',
        }
        (tmp / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        bundle = tmp / 'respaldo.tar'
        with tarfile.open(bundle, 'w') as tar:
            for filename in ('mysql.sql', 'mongo.archive.gz', 'manifest.json'):
                tar.add(tmp / filename, arcname=filename)
        print('3/4 Cifrando AES-256-GCM')
        hash_file_out = encrypt_file(bundle, target, key)
        # Check ciphertext can decrypt with this key, and plaintext hash is unchanged.
        roundtrip = tmp / 'prueba.tar'
        decrypt_file(target, roundtrip, key)
        if hash_file(roundtrip) != hash_file(bundle):
            target.unlink(missing_ok=True)
            raise RuntimeError('Falló comprobación de cifrado/descifrado')
        print('4/4 Archivo cifrado listo para upload-artifact')
        print(f'OK: {target.name} ({target.stat().st_size} bytes) SHA256={hash_file_out}')
        print('Sin datos planos en carpeta de salida. Falta comprobar restauración real en entorno aislado.')
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-dir', default='/out')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        cfg, key = load_config()
        sql_program, mongo_program = ensure_tools()
        if args.check:
            print('OK: configuración y ejecutables disponibles, sin acceso a bases')
            return 0
        perform(Path(args.output_dir), cfg, key, sql_program, mongo_program)
        return 0
    except Exception as exc:
        # Only controlled strings are emitted; do not print exception traceback or subprocess cmd.
        print('ERROR: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
