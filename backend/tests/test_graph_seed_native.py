"""Owned PostgreSQL 17 seed equivalence and bounded-wire tests; unittest only.

Requires explicit TEST_DATABASE_URL and SHA-pinned BTPS_SEED_REFERENCE. No service
fallback, skipped native test, database replacement or production DB is allowed.
"""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import stat
import unittest
import uuid

import psycopg2
from psycopg2 import extensions, sql

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import graph_layer as graph
from mvfe.db.graph_schema import MVFE_GRAPH_SCHEMA_SQL

DATABASES = {'btps_r1_red_01a23b3f', 'btps_r1_green_01a23b3f'}
GRAPH_PATH = BACKEND/'graph_layer.py'
CANONICAL = tuple(graph.PATTERN_SUBGRAPHS)
WRITE_LOG_SQL = """
CREATE TABLE seed_write_order (sequence BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, identity JSONB NOT NULL);
CREATE FUNCTION seed_record_node() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 INSERT INTO seed_write_order(kind,identity) VALUES ('node',jsonb_build_array(NEW.node_type,NEW.node_name));
 RETURN NEW;
END $$;
CREATE FUNCTION seed_record_edge() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 INSERT INTO seed_write_order(kind,identity)
 SELECT 'edge',jsonb_build_array(s.node_type,s.node_name,t.node_type,t.node_name,NEW.edge_type)
 FROM mvfe_graph_nodes s,mvfe_graph_nodes t WHERE s.id=NEW.source_id AND t.id=NEW.target_id;
 RETURN NEW;
END $$;
CREATE TRIGGER seed_node_order AFTER INSERT OR UPDATE ON mvfe_graph_nodes FOR EACH ROW EXECUTE FUNCTION seed_record_node();
CREATE TRIGGER seed_edge_order AFTER INSERT OR UPDATE ON mvfe_graph_edges FOR EACH ROW EXECUTE FUNCTION seed_record_edge();
"""


class CountingCursor(extensions.cursor):
    def execute(self, query, vars=None):
        self.connection.wire_commands += 1
        return super().execute(query, vars)


class CountingConnection(extensions.connection):
    wire_commands = 0


class OwnedPool:
    """One actual native connection with observable checkout/return lifecycle."""
    def __init__(self, connection):
        self.connection = connection
        self.borrowed = False
        self.checkouts = 0
        self.returns = 0

    def getconn(self):
        if self.borrowed:
            raise RuntimeError('Connection already checked out')
        self.borrowed = True
        self.checkouts += 1
        return self.connection

    def putconn(self, connection):
        if connection is not self.connection or not self.borrowed:
            raise RuntimeError('Unexpected connection return')
        self.borrowed = False
        self.returns += 1


@contextmanager
def private_database():
    dsn = os.environ['TEST_DATABASE_URL']
    database = extensions.parse_dsn(dsn).get('dbname')
    if database not in DATABASES:
        raise ValueError('Native seed database is not allowlisted')
    run_id = os.environ['BTPS_SEED_RUN_ID']
    if len(run_id)!=12 or any(character not in '0123456789abcdef' for character in run_id):
        raise ValueError('BTPS_SEED_RUN_ID must be exactly twelve lowercase hex characters')
    connection = psycopg2.connect(dsn, connection_factory=CountingConnection, cursor_factory=CountingCursor,
                                  connect_timeout=10, application_name='btps_seed_native_owned')
    schema = 'btps_seed_' + run_id + '_' + uuid.uuid4().hex[:12]
    created = False
    try:
        if not 170000 <= connection.server_version < 180000:
            raise ValueError('PostgreSQL 17 required')
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(), pg_backend_pid()')
            actual_database, pid = cursor.fetchone()
            if actual_database != database or type(pid) is not int or pid <= 0:
                raise ValueError('Native database identity mismatch')
            print('BTPS_SEED_OWNED_NAMESPACE '+json.dumps({'schema':schema,'backend_pid':pid}),flush=True)
            cursor.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
            created = True
            cursor.execute(sql.SQL('SET search_path TO {}, pg_catalog, public').format(sql.Identifier(schema)))
            cursor.execute('SET statement_timeout TO 15000')
            cursor.execute(MVFE_GRAPH_SCHEMA_SQL)
            cursor.execute(WRITE_LOG_SQL)
        connection.autocommit = False
        yield connection, OwnedPool(connection)
    finally:
        try:
            connection.rollback()
            connection.autocommit = True
            if created:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT nspname FROM pg_namespace WHERE nspname=%s', (schema,))
                    if cursor.fetchone() != (schema,):
                        raise RuntimeError('Owned schema identity lost before cleanup')
                    cursor.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
                    cursor.execute('SELECT count(*) FROM pg_namespace WHERE nspname=%s', (schema,))
                    if cursor.fetchone()[0] != 0:
                        raise RuntimeError('Owned schema remains after cleanup')
        finally:
            connection.close()


@contextmanager
def patterns(items):
    previous = graph.PATTERN_SUBGRAPHS
    graph.PATTERN_SUBGRAPHS = list(items)
    try:
        yield
    finally:
        graph.PATTERN_SUBGRAPHS = previous


def custom_patterns():
    quoted = "fear's \\ quoted ; % 雨"
    return [graph.PatternSubgraph(
        pattern_id='custom-'+str(index), label='label '+str(index), category='category '+str(index),
        emotion_nodes=[quoted, quoted], motive_nodes=['shared'], behavior_nodes=['shared'],
        outcome_nodes=['shared'], principle_nodes=["principle's"],
        causes_edges=[(quoted,'shared'),('missing','shared'),(quoted,'shared')],
        leads_to_edges=[('shared','shared'),('missing','shared')],
        reinforces_edges=[('shared','shared')], breaks_edges=[("principle's",'shared')],
        influences_edges=[("principle's",'shared')], scripture='quoted " source '+str(index))
            for index in range(2)]


def prepare_custom(connection):
    rows = [('Emotion', custom_patterns()[0].emotion_nodes[0], ['retained', {'before':1}]),
            ('Motive','shared',7), ('Behavior','shared', {'before':'behavior'}),
            ('Outcome','shared','retained scalar'), ('Principle',"principle's", {'before':'principle'})]
    with connection.cursor() as cursor:
        for node_type,name,properties in rows:
            cursor.execute("""INSERT INTO mvfe_graph_nodes
                (user_id,node_type,node_name,properties,strength,position_x,position_y,position_z,updated_at)
                VALUES ('__system__',%s,%s,%s,0.375,1.25,-2.5,3.75,'2000-01-01T00:00:00Z')""",
                           (node_type,name,json.dumps(properties)))
        cursor.execute("""INSERT INTO mvfe_graph_edges
            (user_id,source_id,target_id,edge_type,properties,weight,traversal_count,updated_at)
            SELECT '__system__',s.id,t.id,'CAUSES','["retained edge"]'::jsonb,0.25,7,'2000-01-01T00:00:00Z'
            FROM mvfe_graph_nodes s,mvfe_graph_nodes t
            WHERE s.node_type='Emotion' AND t.node_type='Motive'""")
        cursor.execute('TRUNCATE seed_write_order RESTART IDENTITY')
    connection.commit()


def snapshot(connection):
    with connection.cursor() as cursor:
        cursor.execute('SELECT to_jsonb(n) FROM mvfe_graph_nodes n ORDER BY node_type,node_name')
        raw_nodes = [row[0] for row in cursor.fetchall()]
        cursor.execute('SELECT to_jsonb(e) FROM mvfe_graph_edges e ORDER BY id')
        raw_edges = [row[0] for row in cursor.fetchall()]
        cursor.execute('SELECT kind,identity FROM seed_write_order ORDER BY sequence')
        writes = [[row[0],row[1]] for row in cursor.fetchall()]
    by_id = {row['id']:[row['node_type'],row['node_name']] for row in raw_nodes}
    nodes = [[r['node_type'],r['node_name'],r['properties'],r['strength'],
              [r['position_x'],r['position_y'],r['position_z']]] for r in raw_nodes]
    edges = [[by_id[r['source_id']],by_id[r['target_id']],r['edge_type'],r['properties'],
              r['weight'],r['traversal_count']] for r in raw_edges]
    edges.sort(key=lambda row:json.dumps(row,ensure_ascii=False,sort_keys=True))
    normalized = {'nodes':nodes,'edges':edges,'write_order':writes}
    return {'raw_nodes':raw_nodes,'raw_edges':raw_edges,'write_order':writes,'normalized':normalized}


def projection_digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def capture_reference(path):
    """Operator-only fixed baseline capture with the current real seed implementation."""
    path = Path(path)
    if path.exists() or not path.is_absolute() or path.is_relative_to(BACKEND.parent):
        raise ValueError('Baseline must be a fresh absolute path outside the checkout')
    result = {'scope':'LOCAL_PG17_PRE_EDIT_SEED_REFERENCE_ONLY',
              'graph_source_sha256':hashlib.sha256(GRAPH_PATH.read_bytes()).hexdigest(), 'profiles':{}}
    for name,items in [('canonical',CANONICAL),('custom',custom_patterns())]:
        with private_database() as (connection,pool), patterns(items):
            if name=='custom':prepare_custom(connection)
            connection.wire_commands = 0
            counts = graph.seed_patterns_to_postgres(pool)
            commands = connection.wire_commands
            observed = snapshot(connection)
            result['profiles'][name] = {'counts':counts,'wire_commands':commands,'snapshot':observed,
                'normalized_sha256':projection_digest(observed['normalized'])}
    payload = json.dumps(result,ensure_ascii=False,sort_keys=True,indent=2).encode()
    descriptor = os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(descriptor,'wb') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return {'path':str(path),'sha256':hashlib.sha256(payload).hexdigest(),
            'graph_source_sha256':result['graph_source_sha256'],
            'normalized_sha256':{name:profile['normalized_sha256'] for name,profile in result['profiles'].items()}}


def reference():
    path = Path(os.environ['BTPS_SEED_REFERENCE'])
    expected = os.environ['BTPS_SEED_REFERENCE_SHA256']
    if not path.is_absolute() or path.is_relative_to(BACKEND.parent) or path.is_symlink():
        raise ValueError('Unsafe baseline path')
    limit = 2*1024*1024
    descriptor = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(descriptor,'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>limit:
            raise ValueError('Unsafe baseline size/type')
        raw = stream.read(limit+1)
    if len(raw)>limit or hashlib.sha256(raw).hexdigest()!=expected:
        raise ValueError('Baseline byte pin mismatch')
    data = json.loads(raw)
    if len(data['graph_source_sha256'])!=64:
        raise ValueError('Missing original graph source pin')
    for profile in data['profiles'].values():
        if projection_digest(profile['snapshot']['normalized'])!=profile['normalized_sha256']:
            raise ValueError('Baseline normalized projection pin mismatch')
    return data


class GraphSeedNativeTests(unittest.TestCase):
    def test_canonical_wire_command_budget(self):
        baseline = reference()['profiles']['canonical']
        with private_database() as (connection,pool), patterns(CANONICAL):
            connection.wire_commands = 0
            counts = graph.seed_patterns_to_postgres(pool)
            commands = connection.wire_commands
            self.assertEqual(counts,{'nodes':48,'edges':52})
            self.assertEqual(counts,baseline['counts'])
            self.assertEqual(pool.checkouts,1)
            self.assertEqual(pool.returns,1)
            self.assertFalse(pool.borrowed)
            self.assertLessEqual(commands,3,'Canonical seed must use at most three delegated wire commands')

    def test_canonical_native_postimage_and_idempotent_ids(self):
        baseline = reference()['profiles']['canonical']
        with private_database() as (connection,pool), patterns(CANONICAL):
            graph.seed_patterns_to_postgres(pool)
            first = snapshot(connection)
            self.assertEqual(first['normalized'],baseline['snapshot']['normalized'])
            self.assertEqual(projection_digest(first['normalized']),baseline['normalized_sha256'])
            with connection.cursor() as cursor:cursor.execute('TRUNCATE seed_write_order RESTART IDENTITY')
            connection.commit()
            graph.seed_patterns_to_postgres(pool)
            second = snapshot(connection)
            self.assertEqual(second['normalized'],first['normalized'])
            self.assertEqual({r['id'] for r in second['raw_nodes']},{r['id'] for r in first['raw_nodes']})
            self.assertEqual({r['id'] for r in second['raw_edges']},{r['id'] for r in first['raw_edges']})

    def test_repeated_keys_jsonb_array_scalar_and_quoting(self):
        baseline = reference()['profiles']['custom']
        with private_database() as (connection,pool), patterns(custom_patterns()):
            prepare_custom(connection)
            counts = graph.seed_patterns_to_postgres(pool)
            observed = snapshot(connection)
            self.assertEqual(counts,{'nodes':12,'edges':12})
            self.assertEqual(counts,baseline['counts'])
            self.assertEqual(observed['normalized'],baseline['snapshot']['normalized'])
            self.assertEqual(projection_digest(observed['normalized']),baseline['normalized_sha256'])
            self.assertTrue(any(isinstance(r['properties'],list) for r in observed['raw_nodes']))
            self.assertEqual({r['strength'] for r in observed['raw_nodes']},{0.375})
            self.assertTrue(any(r['weight']==0.25 and r['traversal_count']==7 for r in observed['raw_edges']))

    def test_edge_failure_rolls_back_and_connection_recovers(self):
        reference()
        with private_database() as (connection,pool), patterns(CANONICAL):
            graph.seed_patterns_to_postgres(pool)
            before = snapshot(connection)
            with connection.cursor() as cursor:
                cursor.execute("""CREATE FUNCTION seed_reject_edge() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'OWNED_SEED_EDGE_REJECTION'; END $$;
                    CREATE TRIGGER seed_failure BEFORE INSERT OR UPDATE ON mvfe_graph_edges
                    FOR EACH ROW EXECUTE FUNCTION seed_reject_edge();""")
            connection.commit()
            size = 130
            failure_pattern = graph.PatternSubgraph(pattern_id='rollback-page',label='rollback-page',category='rollback-page',
                emotion_nodes=['rollback-e'+str(i) for i in range(size)],
                motive_nodes=['rollback-m'+str(i) for i in range(size)],
                causes_edges=[('rollback-e0','rollback-m0')])
            with patterns([failure_pattern]):
                with self.assertRaisesRegex(psycopg2.Error,'OWNED_SEED_EDGE_REJECTION'):
                    graph.seed_patterns_to_postgres(pool)
            self.assertFalse(pool.borrowed)
            self.assertEqual(pool.returns,2)
            self.assertEqual(snapshot(connection),before)
            with connection.cursor() as cursor:cursor.execute('DROP TRIGGER seed_failure ON mvfe_graph_edges')
            connection.commit()
            self.assertEqual(graph.seed_patterns_to_postgres(pool),{'nodes':48,'edges':52})
            self.assertEqual(pool.returns,3)
            self.assertEqual(snapshot(connection)['normalized']['nodes'],before['normalized']['nodes'])

    def test_none_pool_and_empty_patterns(self):
        reference()
        self.assertEqual(graph.seed_patterns_to_postgres(None),{'nodes':0,'edges':0})
        with private_database() as (connection,pool), patterns([]):
            connection.wire_commands = 0
            self.assertEqual(graph.seed_patterns_to_postgres(pool),{'nodes':0,'edges':0})
            self.assertEqual(connection.wire_commands,0)
            self.assertEqual(pool.checkouts,1)
            self.assertEqual(pool.returns,1)
            self.assertEqual(snapshot(connection)['normalized'],{'nodes':[],'edges':[],'write_order':[]})

    def test_more_than_128_operations_pages_ids_and_foreign_keys(self):
        reference()
        size = 130
        items = [graph.PatternSubgraph(pattern_id='page',label='page',category='page',
                 emotion_nodes=['e'+str(i) for i in range(size)],motive_nodes=['m'+str(i) for i in range(size)],
                 causes_edges=[('e'+str(i),'m'+str(i)) for i in range(size)])]
        with private_database() as (connection,pool), patterns(items):
            connection.wire_commands = 0
            self.assertEqual(graph.seed_patterns_to_postgres(pool),{'nodes':2*size,'edges':size})
            commands = connection.wire_commands
            self.assertLessEqual(commands,math.ceil(2*size/128)+math.ceil(size/128)+1)
            observed = snapshot(connection)
            self.assertEqual(len(observed['raw_nodes']),2*size)
            self.assertEqual(len(observed['raw_edges']),size)
            ids = {r['id'] for r in observed['raw_nodes']}
            self.assertEqual(len(ids),2*size)
            self.assertTrue(all(r['source_id'] in ids and r['target_id'] in ids for r in observed['raw_edges']))
            self.assertEqual(len(observed['write_order']),3*size)


if __name__=='__main__':
    unittest.main()
