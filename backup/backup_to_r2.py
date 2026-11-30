#!/usr/bin/env python3
"""HotelH9: respaldo cifrado de MySQL y MongoDB hacia almacenamiento S3/R2 privado.
No restaura, no elimina datos originales ni escribe en las bases de datos.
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

MAGIC = b'H9BKP1'
AAD = b'HotelH9-Control3-respaldo-v1'
CHUNK_SIZE = 4 * 1024 * 1024


def needed(name: str) -> str:
    value = os.environ.get(name, '').strip()
    if not value:
        raise RuntimeError(f'Falta variable obligatoria: {name}')
    return value


def config():
    cfg = {key: needed(key) for key in [
        'DB_HOST', 'DB_PORT', 'DB_DATABASE', 'DB_USERNAME', 'DB_PASSWORD',
        'MONGODB_URI', 'MONGODB_DATABASE', 'R2_ENDPOINT_URL', 'R2_BUCKET',
        'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'BACKUP_ENCRYPTION_KEY_B64'
    ]}
    if not cfg['R2_ENDPOINT_URL'].startswith('https://'):
        raise RuntimeError('R2_ENDPOINT_URL debe comenzar por https://')
    try:
        port = int(cfg['DB_PORT'])
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError as exc:
        raise RuntimeError('DB_PORT inválido') from exc
    try:
        key = base64.b64decode(cfg['BACKUP_ENCRYPTION_KEY_B64'], validate=True)
    except Exception as exc:
        raise RuntimeError('BACKUP_ENCRYPTION_KEY_B64 no es Base64 válido') from exc
    if len(key) != 32:
        raise RuntimeError('BACKUP_ENCRYPTION_KEY_B64 debe decodificar a 32 bytes')
    return cfg, key


def cmd_version(program: str):
    result = subprocess.run([program, '--version'], capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise RuntimeError(f'La herramienta {program} no pudo ejecutarse')
    return (result.stdout or result.stderr).strip().splitlines()[0]


def run_backup(cmd: list[str], output: Path, *, env=None):
    # Redirigir el volcado a un archivo temporal; no imprimir credenciales ni contenido.
    with output.open('wb') as handle:
        result = subprocess.run(cmd, stdout=handle, stderr=subprocess.PIPE,
                                env=env, timeout=900)
    if result.returncode != 0:
        # No filtramos stderr porque algunos clientes pueden mostrar datos de conexión.
        raise RuntimeError(f'Falló {Path(cmd[0]).name}: código {result.returncode}. Revisar usuario, TLS, permisos y red.')
    if output.stat().st_size < 20:
        raise RuntimeError(f'Archivo de respaldo demasiado pequeño: {output.name}')


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(CHUNK_SIZE), b''):
            digest.update(block)
    return digest.hexdigest()


def encrypt_file(source: Path, target: Path, key: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(AAD)
    with source.open('rb') as inp, target.open('wb') as out:
        out.write(MAGIC + nonce)
        while True:
            block = inp.read(CHUNK_SIZE)
            if not block:
                break
            out.write(encryptor.update(block))
        out.write(encryptor.finalize())
        out.write(encryptor.tag)
    return hash_file(target)


def decrypt_file(source: Path, target: Path, key: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    size = source.stat().st_size
    if size < len(MAGIC) + 12 + 16:
        raise RuntimeError('Archivo cifrado demasiado pequeño')
    with source.open('rb') as inp:
        if inp.read(len(MAGIC)) != MAGIC:
            raise RuntimeError('Formato de backup no reconocido')
        nonce = inp.read(12)
        inp.seek(-16, os.SEEK_END)
        tag = inp.read(16)
        inp.seek(len(MAGIC) + 12)
        remaining = size - len(MAGIC) - 12 - 16
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(AAD)
        try:
            with target.open('wb') as out:
                while remaining:
                    chunk = inp.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise RuntimeError('Archivo truncado')
                    out.write(decryptor.update(chunk))
                    remaining -= len(chunk)
                out.write(decryptor.finalize())
        except Exception:
            target.unlink(missing_ok=True)
            raise


def perform(cfg, key):
    import boto3
    from botocore.config import Config
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    prefix = os.environ.get('BACKUP_PREFIX', 'hotelh9/control3').strip('/')
    object_key = f'{prefix}/{timestamp}/hotel-doble-bd.h9enc'
    with tempfile.TemporaryDirectory(prefix='hotelh9_backup_') as td:
        path = Path(td)
        mysql_path = path / 'mysql.sql'
        mongo_path = path / 'mongo.archive.gz'
        # MYSQL_PWD evita que la contraseña quede en la lista de argumentos de procesos.
        mysql_env = dict(os.environ, MYSQL_PWD=cfg['DB_PASSWORD'])
        dump = shutil.which('mysqldump') or shutil.which('mariadb-dump')
        if not dump:
            raise RuntimeError('No existe mysqldump ni mariadb-dump')
        dump_args = [dump,
            f"--host={cfg['DB_HOST']}", f"--port={cfg['DB_PORT']}",
            f"--user={cfg['DB_USERNAME']}", '--single-transaction', '--quick',
            '--skip-lock-tables', '--no-tablespaces',
        ]
        if Path(dump).name == 'mysqldump':
            dump_args += ['--ssl-mode=REQUIRED', '--set-gtid-purged=OFF']
        else:
            dump_args += ['--ssl']
        dump_args.append(cfg['DB_DATABASE'])
        print('1/4 Respaldo MySQL (lectura, TLS)')
        run_backup(dump_args, mysql_path, env=mysql_env)
        # URI de MongoDB contiene credenciales: NUNCA registrar la línea de ejecución.
        mongo_uri = cfg['MONGODB_URI']
        print('2/4 Respaldo MongoDB Atlas (lectura, BSON comprimido)')
        mongo_cmd = ['mongodump', '--uri', mongo_uri,
                     '--db', cfg['MONGODB_DATABASE'], '--archive', '--gzip']
        run_backup(mongo_cmd, mongo_path)
        manifest = {
            'proyecto': 'HotelH9', 'fecha_utc': timestamp,
            'mysql_db': cfg['DB_DATABASE'], 'mongo_db': cfg['MONGODB_DATABASE'],
            'ficheros': {
                'mysql.sql': {'sha256': hash_file(mysql_path), 'bytes': mysql_path.stat().st_size},
                'mongo.archive.gz': {'sha256': hash_file(mongo_path), 'bytes': mongo_path.stat().st_size},
            },
            'restauracion': 'Restaurar SOLO en bases temporales y comprobar integridad',
        }
        manifest_path = path / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        bundle = path / 'package.tar'
        with tarfile.open(bundle, 'w') as tf:
            for filename in ['mysql.sql', 'mongo.archive.gz', 'manifest.json']:
                tf.add(path / filename, arcname=filename)
        encrypted = path / 'hotel-doble-bd.h9enc'
        print('3/4 Cifrado autenticado AES-256-GCM (clave externa)')
        sha256 = encrypt_file(bundle, encrypted, key)
        # Prueba local: descifrar, verificar hashes y el manifiesto antes de subir.
        roundtrip = path / 'roundtrip.tar'
        decrypt_file(encrypted, roundtrip, key)
        if hash_file(bundle) != hash_file(roundtrip):
            raise RuntimeError('Error de integridad al descifrar copia local')
        print('4/4 Subiendo objeto privado a R2')
        s3 = boto3.client('s3', endpoint_url=cfg['R2_ENDPOINT_URL'],
                          aws_access_key_id=cfg['R2_ACCESS_KEY_ID'],
                          aws_secret_access_key=cfg['R2_SECRET_ACCESS_KEY'],
                          region_name='auto', config=Config(signature_version='s3v4'))
        s3.upload_file(str(encrypted), cfg['R2_BUCKET'], object_key,
                       ExtraArgs={'Metadata': {'sha256': sha256, 'origen': 'hotelh9-control3'}})
        response = s3.head_object(Bucket=cfg['R2_BUCKET'], Key=object_key)
        if response.get('ContentLength') != encrypted.stat().st_size or response.get('Metadata', {}).get('sha256') != sha256:
            raise RuntimeError('La verificación remota de tamaño/hash de metadatos no coincide')
        print(f'OK: objeto creado {object_key} | {encrypted.stat().st_size} bytes')
        print('AVISO: el hash remoto en metadata NO reemplaza una prueba periódica de restauración real.')


def main():
    parser = argparse.ArgumentParser(description='Backup externo cifrado HotelH9')
    parser.add_argument('--check', action='store_true', help='verifica variables y herramientas sin acceso a bases')
    args = parser.parse_args()
    try:
        cfg, key = config()
        print('MySQL client:', cmd_version(shutil.which('mysqldump') or shutil.which('mariadb-dump') or 'mysqldump'))
        print('MongoDB tools:', cmd_version('mongodump'))
        print('Configuración y clave de 256 bits: válidas (no se muestran secretos).')
        if not args.check:
            perform(cfg, key)
        return 0
    except Exception as exc:
        print('ERROR:', str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
