package core

import (
	"archive/tar"
	"bufio"
	"compress/gzip"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

type countReader struct {
	r io.Reader
	n int64
}

func (c *countReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.n += int64(n)
	return n, err
}

// SafeJoin joins an archive entry name onto dest and refuses anything that would escape dest ("../", absolute paths).
func SafeJoin(dest, name string) (string, error) {
	clean := filepath.Clean(filepath.FromSlash(strings.TrimLeft(name, "/\\")))
	if clean == "." {
		return dest, nil
	}
	if filepath.IsAbs(clean) || clean == ".." || strings.HasPrefix(clean, ".."+string(filepath.Separator)) || filepath.VolumeName(clean) != "" {
		return "", fmt.Errorf("unsafe path in archive: %q", name)
	}
	return filepath.Join(dest, clean), nil
}

// ExtractTarGz unpacks a .tar.gz from the payload into dest. `size` is the compressed size (for progress).
// Only regular files and directories are created; links and device files are ignored.
func ExtractTarGz(fsys fs.FS, name, dest string, progress func(frac float64, file string)) (int, error) {
	f, err := fsys.Open(name)
	if err != nil {
		return 0, fmt.Errorf("installer payload is missing %s: %w", name, err)
	}
	defer f.Close()
	var size int64
	if st, err := f.Stat(); err == nil {
		size = st.Size()
	}
	cr := &countReader{r: bufio.NewReaderSize(f, 1<<20)}
	gz, err := gzip.NewReader(cr)
	if err != nil {
		return 0, fmt.Errorf("%s is not a valid archive: %w", name, err)
	}
	defer gz.Close()
	tr := tar.NewReader(gz)
	files := 0
	for {
		h, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return files, fmt.Errorf("reading %s: %w", name, err)
		}
		target, err := SafeJoin(dest, h.Name)
		if err != nil {
			return files, err
		}
		switch h.Typeflag {
		case tar.TypeDir:
			if err := os.MkdirAll(target, 0o755); err != nil {
				return files, err
			}
		case tar.TypeReg:
			if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
				return files, err
			}
			mode := os.FileMode(h.Mode).Perm() | 0o644
			out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
			if err != nil {
				return files, fmt.Errorf("cannot write %s: %w (is the program still running?)", target, err)
			}
			if _, err := io.Copy(out, tr); err != nil {
				out.Close()
				return files, err
			}
			if err := out.Close(); err != nil {
				return files, err
			}
			files++
			if progress != nil && files%25 == 0 && size > 0 {
				progress(float64(cr.n)/float64(size), h.Name)
			}
		}
	}
	if progress != nil {
		progress(1, "")
	}
	return files, nil
}

// CopyOut writes one payload file to disk (used for the Tesseract setup program and the launcher).
func CopyOut(fsys fs.FS, name, target string, mode os.FileMode) error {
	in, err := fsys.Open(name)
	if err != nil {
		return fmt.Errorf("installer payload is missing %s: %w", name, err)
	}
	defer in.Close()
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return err
	}
	out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}
