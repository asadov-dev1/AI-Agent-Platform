content = open('sse_state_machine.test.ts', 'r').read()

# Remove unused helper functions at end of file
old = '''    function setIsLoadingMessages(loading: boolean) {
      // Mock - no-op for test
    }

    function setMessageError(error: string | null) {
      // Mock - no-op for this test
    }
  });
});'''

new = '''    });'''

if old in content:
    content = content.replace(old, new)
    with open('sse_state_machine.test.ts', 'w') as f:
        f.write(content)
    print('SUCCESS: Removed unused helper functions')
else:
    print('FAILED: oldString not found')
    # Debug: show what's around line 354
    lines = content.split('\n')
    for i, line in enumerate(lines[353:359], start=354):
        print(f'{i}: {repr(line)}')
