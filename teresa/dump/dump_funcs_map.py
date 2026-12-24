from teresa.dump.lt1_dump_data import lt1_dump_data
from teresa.dump.lt1_dump_header2doris import lt1_dump_header2doris

from teresa.dump.lt4_dump_data import lt4_dump_data
from teresa.dump.lt4_dump_header2doris import lt4_dump_header2doris

from teresa.dump.bc_dump_data import bc_dump_data
from teresa.dump.bc_dump_header2doris import bc_dump_header2doris

from teresa.dump.csk_dump_data import csk_dump_data
from teresa.dump.csk_dump_header2doris import csk_dump_header2doris

from teresa.dump.siweix_dump_data import siweix_dump_data
from teresa.dump.siweix_dump_header2doris import siweix_dump_header2doris

dump_header2doris_funcs = {
    'LT1': lt1_dump_header2doris,
    'LT4': lt4_dump_header2doris,
    'BC': bc_dump_header2doris,
    'CSK': csk_dump_header2doris,
    'SIWEIX': siweix_dump_header2doris,
}

dump_data_funcs = {
    'LT1': lt1_dump_data,
    'LT4': lt4_dump_data,
    'BC': bc_dump_data,
    'CSK': csk_dump_data,
    'SIWEIX': siweix_dump_data,
}
    