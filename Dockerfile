FROM apache/superset:4.1.1

USER root
RUN pip install --no-cache-dir \
    "shillelagh[gsheetsapi]==1.2.*" \
    "psycopg2-binary>=2.9" \
    "Pillow"

# Bake config + bootstrap into the image so cloud platforms that don't mount
# volumes (Railway, Render, Fly) pick them up automatically.
COPY superset_config.py /app/pythonpath/superset_config.py
COPY bootstrap.sh /app/bootstrap.sh
COPY build_dashboard.py /app/build_dashboard.py
RUN chmod +x /app/bootstrap.sh

# Branding assets — served at /static/assets/images/branding/...
RUN mkdir -p /app/superset/static/assets/images/branding
COPY branding/ /app/superset/static/assets/images/branding/
RUN chown -R superset:superset /app/superset/static/assets/images/branding

USER superset

ENTRYPOINT ["/bin/bash", "/app/bootstrap.sh"]
