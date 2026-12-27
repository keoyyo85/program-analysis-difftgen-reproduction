"""Acquire only selected public files, verify fixed bytes, build labelled cases."""
import sys
import csv
import difflib
import hashlib
import io
import json
from pathlib import Path
import re
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
COMMIT = '2736b6fe0b3fa22ec8e2b4184897ecadb021fc78'
RAW = 'https://raw.githubusercontent.com/apache/commons-io/'+COMMIT+'/'
FILES = {
 'FilenameUtils-fixed.java': (RAW+'src/main/java/org/apache/commons/io/FilenameUtils.java', 'dc05d2223824423dba5a7da91ea455763508924ae67216df48ca7303d19f4196'),
 'FilenameUtilsTestCase-fixed.java': (RAW+'src/test/java/org/apache/commons/io/FilenameUtilsTestCase.java', 'd580d1b25654f38f7f8373e30349ce59bb12e11c01ea902c14bf64938c55c862'),
 'TestUtils.java': (RAW+'src/test/java/org/apache/commons/io/testtools/TestUtils.java', '571793d477059c117d0858719d79aab2f102afc77634c073421c086af4bdfc2d'),
 'IO-556.patch': ('https://github.com/apache/commons-io/commit/'+COMMIT+'.patch', 'e5f442d0937dcb85469a9d0e27fa714db814a959b6c0519fa161d548ce9ba01d'),
 'commons-io-2.7.jar': ('https://repo.maven.apache.org/maven2/commons-io/commons-io/2.7/commons-io-2.7.jar','4547858fff38bbf15262d520685b184a3dce96897bc1844871f055b96e8f6e95'),
}

def sha(b): return hashlib.sha256(b).hexdigest()

def verify_bytes(name, data, expected):
    if sha(data) != expected:
        raise ValueError(f"SHA-256 mismatch: {name}. Check the source or cached file.")

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data: raise ValueError('refuse to overwrite different bytes: '+str(path))
    else: path.write_bytes(data)

def reverse_file(fixed, patch, path):
    section = patch.split('diff --git a/'+path+' b/'+path+'\n',1)[1].split('diff --git ',1)[0]
    lines = section.splitlines(True); hunks=[]; i=0
    while i<len(lines):
        m=re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@',lines[i])
        if not m: i+=1; continue
        i+=1; old=[]; new=[]
        while i<len(lines) and not lines[i].startswith('@@'):
            s=lines[i]; i+=1
            if not s or s[0] not in ' +-': continue
            if s[0] in ' -': old.append(s[1:])
            if s[0] in ' +': new.append(s[1:])
        assert len(new)==int(m[4] or 1) and len(old)==int(m[2] or 1)
        hunks.append((int(m[3])-1,old,new))
    result=fixed.splitlines(True)
    for start,old,new in reversed(hunks):
        assert result[start:start+len(new)]==new, 'official reverse hunk mismatch'
        result[start:start+len(new)]=old
    return ''.join(result)

def main():
    cache=ROOT/'work/dependencies'; cache.mkdir(parents=True,exist_ok=True)
    for name,(url,expected) in FILES.items():
        if "--dependencies-only" in sys.argv and not name.endswith(".jar"): continue
        dest=cache/name
        if not dest.exists():
            with urllib.request.urlopen(url, timeout=60) as r: data=r.read()
            verify_bytes(name, data, expected)
            save(dest,data)
        verify_bytes(name, dest.read_bytes(), expected)
        print(f"Verified {dest.name}")
    if "--dependencies-only" in sys.argv: return
    base=ROOT/'cases/real/vul4j14'; patch=(cache/'IO-556.patch').read_bytes().decode()
    source_path='src/main/java/org/apache/commons/io/FilenameUtils.java'
    fixed=(cache/'FilenameUtils-fixed.java').read_bytes().decode()
    before=reverse_file(fixed,patch,source_path)
    blob=lambda s: hashlib.sha1(('blob '+str(len(s.encode()))+'\0').encode()+s.encode()).hexdigest()
    if not (blob(before).startswith('51a128bc633') and blob(fixed).startswith('30f2343e42d')):
        raise ValueError("Unexpected upstream source or patch context")
    save(base/'before/FilenameUtils.java', before.encode())
    save(base/'reference/FilenameUtils.java', fixed.encode())
    save(base/'upstream/FilenameUtils.java', fixed.encode())
    needle='return isValidHostName(hostnamePart) ? pos : NOT_FOUND;'
    if not (fixed.count(needle)==1):
        raise ValueError("Unexpected upstream source or patch context")
    synthetic={
      'incomplete': fixed.replace(needle,"return fileName.charAt(0) == '\\\\' || isValidHostName(hostnamePart) ? pos : NOT_FOUND;"),
      'regression': fixed.replace(needle,'return hostnamePart.length() > 1 && isValidHostName(hostnamePart) ? pos : NOT_FOUND;'),
    }
    for name,source in synthetic.items(): save(base/name/'FilenameUtils.java', source.encode())
    test_path='src/test/java/org/apache/commons/io/FilenameUtilsTestCase.java'
    original_test=reverse_file((cache/'FilenameUtilsTestCase-fixed.java').read_bytes().decode(),patch,test_path)
    if not (blob(original_test).startswith('5404868fa44')):
        raise ValueError("Unexpected upstream source or patch context")
    save(base/'original-tests/FilenameUtilsTestCase.java',original_test.encode())
    save(base/'original-tests/TestUtils.java',(cache/'TestUtils.java').read_bytes())
    save(base/'provenance/upstream.patch',patch.encode())
    # Only selected metadata row is delivered, not a whole dataset/project.
    metadata=cache/'vul4j_dataset.csv'
    if metadata.exists():
        rows=list(csv.DictReader(io.StringIO(metadata.read_bytes().decode())))
        row=next(r for r in rows if r['vul_id']=='VUL4J-14')
        save(base/'provenance/vul4j-row.json',json.dumps(row,indent=2).encode())
    record={'vul_id':'VUL4J-14','cve':'CVE-2021-29425','upstream_commit':COMMIT,
      'upstream_blob_before':blob(before),'upstream_blob_fixed':blob(fixed),
      'assembly':'byte-exact fixed source with official patch reversed; git blob IDs checked',
      'download_sources':{n:{'url':u,'sha256':h} for n,(u,h) in FILES.items()},
      'labels':{'upstream':'developer_fix_positive_control','incomplete':'AI_assisted_synthetic_incomplete_patch_not_author_patch',
                'regression':'AI_assisted_synthetic_regression_patch_not_author_patch'},
      'scope':'one class + original single-class test suite, not a full Vul4J checkout',
      'generator_isolation':'A sees only before/candidate/diff/allowed domain config; reference and test expected values are B/C-only'}
    save(base/'provenance/sources.json',json.dumps(record,indent=2).encode())
    for name,source in {'upstream':fixed,**synthetic}.items():
        diff=''.join(difflib.unified_diff(before.splitlines(True),source.splitlines(True),fromfile='a/FilenameUtils.java',tofile='b/FilenameUtils.java'))
        save(base/name/'patch.diff',diff.encode())
    print('Prepared Vul4J-14; original blob hashes verified; two synthetic patches explicitly labelled')

if __name__=='__main__': main()
