FROM zimmes/deals-generator:f500b39 AS generator
FROM zimmes/control-plane-curves:6a0efa1 AS compiler
USER root
RUN apt-get update && apt-get install -y --no-install-recommends g++
WORKDIR /build
COPY tzummes_team_calculation_worker/ ./
RUN arrow=$(python -c 'import pyarrow;print(pyarrow.get_library_dirs()[0])') && \
    g++ -std=c++20 -O2 -DCASHFLOW_TRACE -Iinclude -I"$arrow/include" tools/deal_trace.cpp \
    src/domain/*.cpp src/adapters/arrow/cashflow_arrow.cpp -Wl,-rpath,"$arrow" "$arrow"/libarrow.so.* -o /deal-trace
FROM zimmes/control-plane-curves:6a0efa1
COPY --from=compiler /deal-trace /usr/local/bin/deal-trace
RUN pip install --no-cache-dir pg8000==1.31.5
COPY --from=generator /app /usr/local/bin/deals-generator
COPY scripts/portfolio.py devops/apps/dashboard/*.py /dashboard/scripts/
COPY devops/apps/portfolio.yml /dashboard/devops/apps/
USER 65534
ENTRYPOINT ["python","-B","/dashboard/scripts/server.py"]
