# HotelH9 — respaldos de Control 3 con GitHub Actions (7 días)

**Alcance:** sustitución del programador de respaldo Render Cron + almacenamiento Cloudflare R2 por GitHub Actions y artefactos **cifrados AES-256-GCM**. Las bases de MySQL Aiven y MongoDB Atlas son **solo lectura** para esta tarea. No cambia la aplicación Laravel ni los servicios Render ya publicados. Esta instalación **no despliega el código automáticamente**: requiere subir los archivos y configurar secretos.

## 1. Fechas, alcance y costos

- Programación: **30 de noviembre al 6 de diciembre de 2026**, 06:27 hora de Chile continental de verano (09:27 UTC). El disparador programado deja de producir respaldos a partir del 7 de diciembre UTC; **deshabilita el workflow programado después** para no seguir consumiendo jobs vacíos.
- `workflow_dispatch` permite ejecutar una prueba manual en cualquier momento.
- El repositorio **debe ser privado**. Los artefactos son ficheros cifrados `.h9enc`; aun así no conviene alojarlos en un repositorio público.
- GitHub Free incluye una asignación mensual de ejecución y almacenamiento para repositorios privados; **el costo esperado será cero si permaneces dentro de esas cuotas**, pero no se garantiza costo cero en toda cuenta. Revisa `Settings → Billing and licensing → Actions` y habilita alertas de gasto.
- `retention-days: 14`. Si el repositorio/organización tiene un máximo de retención menor, ajusta la política antes de ejecutar (GitHub puede rechazar el valor superior a su política).
- Los respaldos creados en noviembre seguirán contando contra almacenamiento de artefactos hasta que expiren o los borres.

## 2. Instalar sobre tu Laravel actual

Trabaja en `C:\Users\Sprkzx\Downloads\HotelH9_Etapa3_Aiven_migracion_segura\HotelH9_Etapa3_Aiven_migracion_segura`, donde existe `artisan`. No copies el proyecto histórico ZIP sobre el actual.

```powershell
$zip = "$HOME\Downloads\HotelH9_GitHubActions_7dias.zip"
$destino = "$HOME\Downloads\HotelH9_GitHubActions_7dias_extraido"
Expand-Archive -LiteralPath $zip -DestinationPath $destino -Force
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
& "$destino\HotelH9_GitHubActions_7dias\INSTALAR_GITHUB_ACTIONS.ps1" -Proyecto (Get-Location).Path
```

Verifica:

```powershell
Test-Path .\.github\workflows\hotelh9-backup.yml
Test-Path .\backup\backup_to_artifact.py
Test-Path .\Dockerfile.github-backup
```

Los tres resultados deben dar `True`.

## 3. Configurar GitHub Secrets (sin compartirlos)

En el **repositorio privado que utiliza HotelH9**, ve a **Settings → Secrets and variables → Actions → New repository secret**. Coloca las siguientes variables y sus valores reales **SIN usar `${{ }}` en el valor**:

| Secret obligatorio | Qué poner |
|---|---|
| `DB_HOST` | Host actual de Aiven, tomado de Laravel/Aiven; **no** la IP resuelta temporalmente |
| `DB_PORT` | Puerto actual de Aiven, previamente `18309` (verifica que siga vigente) |
| `DB_DATABASE` | `gestion_hotel` |
| `DB_USERNAME` | Usuario MySQL **de respaldo, solo lectura**, con permisos adecuados para `mysqldump` |
| `DB_PASSWORD` | Contraseña del usuario anterior |
| `MONGODB_URI` | URI `mongodb+srv://USUARIO:CLAVE@HOST/...` de un usuario de **solo lectura**, porcentaje-codificando caracteres reservados |
| `MONGODB_DATABASE` | `gestion_hotel_control2` (verifica que siga siendo la base del servicio Render) |
| `BACKUP_ENCRYPTION_KEY_B64` | Clave AES-256 Base64 creada localmente; **guarda otra copia en tu gestor de contraseñas** |

**Secret opcional recomendado:** `MYSQL_SSL_CA_B64` = CA PEM de Aiven codificada en Base64, para que el cliente MySQL/MariaDB compruebe el certificado del servidor. Sin CA, el cliente usa cifrado TLS pero no realiza la verificación explícita de CA del paquete.

Genera la clave en PowerShell sin subirla a GitHub como archivo:

```powershell
$bytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
[Convert]::ToBase64String($bytes)
```

Copia el resultado directamente al secret `BACKUP_ENCRYPTION_KEY_B64` y a un gestor de contraseñas **fuera de GitHub**. **Sin esa clave no podrás recuperar los backups**. No envíes el resultado por chat.

Si quieres verificar TLS con certificado descargado de Aiven:

```powershell
# Ruta EJEMPLO: cambia por el certificado CA descargado desde Aiven.
[Convert]::ToBase64String([IO.File]::ReadAllBytes('C:\RUTA\A\AIVEN_CA.pem'))
```

**Seguridad:** si todavía utilizas la antigua contraseña de MongoDB que alguna vez fue compartida en un chat, cámbiala y actualiza las conexiones del sistema. Utiliza usuarios exclusivos de respaldo siempre que sea posible.

## 4. Subir solo el parche al repositorio

En PowerShell, dentro de la raíz Laravel:

```powershell
git status --short
git check-ignore -v .env
# Si .env NO está ignorado, detente y agrega .env al .gitignore antes de subir nada.
git add .github/workflows/hotelh9-backup.yml Dockerfile.github-backup backup/backup_to_r2.py backup/backup_to_artifact.py docs/GUIA_GITHUB_ACTIONS_7_DIAS.md
git diff --cached --stat
git commit -m "Control 3: respaldo diario cifrado con GitHub Actions"
git push
```

**Importante:** comprueba la rama con `git branch --show-current` y que el workflow haya llegado a la **rama predeterminada** (`main` u otra). Los eventos programados corren solo en la rama predeterminada. Si trabajas en una rama de funcionalidad, crea/une el Pull Request primero. Evita incluir archivos `.env`, dumps `.sql`, `.archive.gz`, claves y `.h9enc`.

## 5. Ejecutar una prueba real y obtener evidencia

En tu repositorio → pestaña **Actions** → selecciona **HotelH9 - respaldo diario 7 dias** → **Run workflow** → selecciona la rama predeterminada → Run workflow.

El flujo debe mostrar las etapas:

1. Construir el contenedor independiente con `mysqldump` (MySQL 8) y `mongodump`.
2. Exportar las dos bases de datos (solo lecturas).
3. Cifrar y verificar localmente el paquete (`hotelh9-<fecha>.h9enc`).
4. `actions/upload-artifact@v4`: guardar el archivo cifrado 14 días como artefacto del run.

Cuando la ejecución esté **verde**, entra al detalle de la ejecución y descarga el artefacto `hotelh9-cifrado-...` desde **Artifacts**. Los artefactos de GitHub pueden venir dentro de un ZIP: extrae el `.h9enc` sin renombrar su extensión.

Si la ejecución falla, **no** pegues logs que contengan URI ni claves; comparte solamente el error sin credenciales. Documenta fecha UTC, ID de run, resultado, tamaño del artefacto y SHA-256 (el script lo imprime). Haz capturas del workflow verde y del artefacto generado.

## 6. Comprobación de conectividad (punto más delicado)

GitHub-hosted runners usan **IPs de salida variables**. Que Laravel en tu PC se conecte a Aiven/Atlas **no significa** que un runner de GitHub pueda acceder. Atlas utiliza una lista de IPs autorizadas y Aiven puede tener `Trusted Sources`.

- **No habilites `0.0.0.0/0` de forma permanente en Atlas o Aiven.** Es una apertura de red demasiado amplia para datos de huéspedes.
- Si el primer run falla con timeout / `not authorized` por red, una solución segura es ejecutar el mismo respaldo desde un **runner autoalojado** en tu PC (encendido al momento programado) o desde un runner con IP fija autorizada. No podrás usar tal cual el Docker workflow de Ubuntu sobre un Windows autoalojado; requiere adaptar el job y las herramientas locales.
- Alternativamente, un administrador puede automatizar una autorización temporal **/32** de la IP saliente de cada ejecución usando la API de Atlas y retirarla al terminar, con un usuario de mínimos privilegios. No está implementado en este parche porque requeriría credenciales administrativas adicionales.
- La opción de la cuenta de servicio de Atlas dedicada de solo lectura y cifrado de extremo a extremo es importante, pero **no sustituye** la seguridad de la red.

## 7. Comprobar que se puede restaurar (en base temporal)

**No** intentes restaurar en las bases `gestion_hotel` ni `gestion_hotel_control2` actuales.

Descarga el archivo `.h9enc` a una carpeta fuera del repositorio. En PowerShell define la clave de cifrado solo en tu sesión (no la envíes al chat ni la escribas en el historial si puedes evitarlo):

```powershell
$env:BACKUP_ENCRYPTION_KEY_B64 = Read-Host "Pega la clave Base64 privada"
python backup/decrypt_local.py "C:\RESPALDOS\hotelh9-YYYYMMDDTHHMMSSZ.h9enc" "C:\RESPALDOS\recuperacion.tar"
python backup/verificar_archivo_local.py "C:\RESPALDOS\recuperacion.tar"
```

Las herramientas `backup/decrypt_local.py` y `backup/verificar_archivo_local.py` se instalaron en el Control 3 anterior. Requieren `pip install cryptography`. `verificar_archivo_local.py` comprueba hashes, **pero no prueba una restauración real**. Para aprobar Control 3, crea bases temporales aisladas y restaura ahí con `mysql` y `mongorestore`, comparando recuentos y consultas.

Guarda una copia del archivo cifrado fuera de GitHub y elimina copias descifradas locales cuando termines las pruebas.

## 8. Qué ocurre después del 6 de diciembre

- Las ejecuciones automáticas desde el 7 de diciembre de 2026 UTC saldrán sin generar nuevos respaldos.
- En GitHub ve a **Actions → HotelH9 - respaldo diario 7 dias → ⋯ → Disable workflow** o elimina el bloque `schedule:` y confirma el cambio en la rama predeterminada.
- Los artefactos antiguos podrán descargarse mientras no hayan expirado. Si el repositorio impone una retención menor a 14 días, aplica su límite.

## 9. Evidencias recomendadas para la presentación

- Captura de GitHub → Actions mostrando el primer `Run workflow` exitoso.
- Captura del artefacto cifrado con nombre y tamaño.
- Manifest SHA-256 verificado sin mostrar datos personales.
- Captura de restauración en una base temporal: conteos de huéspedes, reservas y habitaciones.
- Cron anotado en informe: `27 9 * * *`, diariamente durante siete días, expiración lógica el 7/12/2026.
- Explicación del enfoque: el respaldo se ejecuta **fuera del servidor web Render** y no requiere Cron Job de pago.

## Referencias oficiales

- [GitHub: eventos `schedule`/`workflow_dispatch`](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
- [GitHub: gestión de secretos](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)
- [GitHub: artefactos](https://docs.github.com/en/actions/tutorials/store-and-share-data)
- [GitHub: facturación](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [GitHub: runners e IPs dinámicas](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
