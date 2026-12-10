-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
--
-- An on-run-end hook that names the semantic views this run built and the pbipgen command that
-- regenerates their Power BI projects. A dbt hook runs SQL, not programs, so it cannot call
-- pbipgen itself: run pbipgen_after_dbt.py after dbt, or paste the logged command. In
-- dbt_project.yml:
--
--     on-run-end:
--       - "{{ pbipgen_on_run_end(results) }}"
{% macro pbipgen_on_run_end(results) %}
  {% if execute %}
    {% set views = [] %}
    {% for result in results %}
      {% if result.node.resource_type == 'model'
            and result.node.config.materialized == 'semantic_view'
            and result.status == 'success' %}
        {% do views.append((result.node.database ~ '.' ~ result.node.schema ~ '.'
                            ~ (result.node.alias or result.node.name)) | upper) %}
      {% endif %}
    {% endfor %}
    {% for view in views %}
      {% do log('pbipgen: semantic view ' ~ view ~ ' changed; run '
                ~ 'pbipgen generate ' ~ view ~ ' --warehouse <WH> --merge-into pbip/'
                ~ view.split('.')[-1], info=True) %}
    {% endfor %}
  {% endif %}
  select 1
{% endmacro %}
