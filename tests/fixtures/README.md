Real dumps captured in Phase 0 go here:

* `matter_binding_<switch>.json`: value of attribute `<ep>/30/0` on a switch
* `matter_group_table_<bulb>.json`: value of attribute `0/63/1` on a bulb
* `zha_bind_table_<device>.json`: Mgmt_Bind_rsp entries

`test_matter_parse.py` uses synthetic data shaped like the Matter Server
cache until these exist.
