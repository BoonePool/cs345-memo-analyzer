# App Service startup command (Part F1).
#
# ffmpeg is deliberately NOT installed here. Installing it on every cold start used CPU from the
# free tier's daily allowance, and the site was switched off by quota. Without ffmpeg, WAV uploads
# and typed input work; MP3, M4A, OGG and WebM uploads return HTTP 415 with a message to re-export as WAV.
#
# One worker only: sessions live in this process's memory (see README limitations).
# Threads let several requests wait on Azure at the same time.

# Packages are pre-installed in .python_packages by deploy_part_f.sh (no build on Azure,
# which keeps the free tier's daily CPU allowance intact).
export PYTHONPATH="$PWD/.python_packages/lib/site-packages${PYTHONPATH:+:$PYTHONPATH}"

exec gunicorn --bind=0.0.0.0:${PORT:-8000} --timeout 600 --workers 1 --threads 8 app:app
