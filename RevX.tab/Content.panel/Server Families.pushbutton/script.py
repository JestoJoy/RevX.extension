# -*- coding: utf-8 -*-
"""Family Browser – pick a Revit project, browse its loadable families by category, 
   select multiple families and load them into the current project."""

import os, sys, clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

import System
from System.Windows import (Window, SizeToContent, Thickness,
                            HorizontalAlignment, VerticalAlignment,
                            FontWeight, WindowStartupLocation, ResizeMode,
                            GridLength, GridUnitType)
from System.Windows.Controls import (TreeView, TreeViewItem, Image, DockPanel,
                                     Grid, Border, TextBlock, Button, StackPanel,
                                     ColumnDefinition, Orientation, Dock,
                                     CheckBox, ScrollViewer)
from System.Windows.Media.Imaging import BitmapImage
from System.Windows.Media import Brushes, Stretch

from pyrevit import forms, revit, DB, UI

doc = revit.doc
uidoc = revit.uidoc
app = doc.Application

# ---------- Copy family from source project to current project ----------
def copy_family_to_project(source_doc, family):
    """Copy a Family element from source_doc into the active doc.
    Returns the copied Family in the active doc."""
    clr.AddReference("RevitServices")
    from RevitServices.Persistence import DocumentManager
    from Autodesk.Revit.DB import ElementTransformUtils, CopyPasteOptions

    opts = CopyPasteOptions()
    copied_ids = ElementTransformUtils.CopyElements(
        source_doc,
        [family.Id],
        doc,
        Transform.Identity,
        opts
    )
    if not copied_ids:
        return None
    return doc.GetElement(copied_ids[0])

# ---------- Main window ----------
class FamilyBrowserWindow(Window):
    def __init__(self, families_by_category):
        """
        families_by_category: dict {category_name: [(family_name, family_id, source_doc)]}
        """
        self.families_data = families_by_category
        self.selected_families = []   # will hold (family_id, source_doc)

        self.Title = "Family Browser – Pick from Project"
        self.WindowStartupLocation = WindowStartupLocation.CenterScreen
        self.ResizeMode = ResizeMode.NoResize
        self.Width = 1050
        self.Height = 700

        grid = Grid()
        grid.Margin = Thickness(10)

        col1 = ColumnDefinition()
        col1.Width = GridLength(400)
        col2 = ColumnDefinition()
        col2.Width = GridLength(1, GridUnitType.Star)
        grid.ColumnDefinitions.Add(col1)
        grid.ColumnDefinitions.Add(col2)

        # TreeView inside a scroll viewer (though TreeView already scrolls)
        self.tree = TreeView()
        self.tree.Background = Brushes.WhiteSmoke
        self.tree.BorderThickness = Thickness(1)
        self.tree.BorderBrush = Brushes.LightGray
        self.tree.FontSize = 13
        Grid.SetColumn(self.tree, 0)
        grid.Children.Add(self.tree)

        # Right side
        dock = DockPanel()
        Grid.SetColumn(dock, 1)
        dock.Margin = Thickness(10, 0, 0, 0)
        dock.LastChildFill = True
        grid.Children.Add(dock)

        sp = StackPanel()
        sp.Orientation = Orientation.Horizontal
        sp.Margin = Thickness(0, 0, 0, 8)
        DockPanel.SetDock(sp, Dock.Top)
        dock.Children.Add(sp)

        title_txt = TextBlock()
        title_txt.Text = "Preview"
        title_txt.FontWeight = FontWeight.FromOpenTypeWeight(700)
        title_txt.FontSize = 14
        title_txt.VerticalAlignment = VerticalAlignment.Center
        title_txt.Margin = Thickness(0, 0, 10, 0)
        sp.Children.Add(title_txt)

        self.load_btn = Button()
        self.load_btn.Content = "Load Selected"
        self.load_btn.Width = 120
        self.load_btn.Height = 28
        self.load_btn.IsEnabled = False
        self.load_btn.Background = Brushes.DodgerBlue
        self.load_btn.Foreground = Brushes.White
        self.load_btn.FontWeight = FontWeight.FromOpenTypeWeight(700)
        self.load_btn.BorderThickness = Thickness(0)
        sp.Children.Add(self.load_btn)

        self.preview_border = Border()
        self.preview_border.BorderThickness = Thickness(1)
        self.preview_border.BorderBrush = Brushes.LightGray
        self.preview_border.Background = Brushes.White
        dock.Children.Add(self.preview_border)

        self.no_preview_text = TextBlock()
        self.no_preview_text.Text = "No Preview Available"
        self.no_preview_text.FontSize = 16
        self.no_preview_text.Foreground = Brushes.Gray
        self.no_preview_text.HorizontalAlignment = HorizontalAlignment.Center
        self.no_preview_text.VerticalAlignment = VerticalAlignment.Center
        self.preview_border.Child = self.no_preview_text

        self.Content = grid

        self.tree.SelectedItemChanged += self.on_tree_selection
        self.load_btn.Click += self.on_load_click

        self._build_tree()
        self.ShowDialog()

    def _build_tree(self):
        """Populate tree with categories and family checkboxes."""
        for cat_name, families in sorted(self.families_data.items()):
            cat_item = TreeViewItem()
            cat_item.Header = cat_name
            cat_item.FontWeight = FontWeight.FromOpenTypeWeight(700)
            cat_item.Tag = None
            for fam_name, fam_id, src_doc in sorted(families, key=lambda x: x[0]):
                fam_item = TreeViewItem()
                # Create header with CheckBox + name
                sp = StackPanel()
                sp.Orientation = Orientation.Horizontal
                chk = CheckBox()
                chk.VerticalAlignment = VerticalAlignment.Center
                chk.Margin = Thickness(0, 0, 5, 0)
                # Store family info in CheckBox's Tag
                chk.Tag = (fam_id, src_doc)
                chk.Checked += self.on_checkbox_changed
                chk.Unchecked += self.on_checkbox_changed

                txt = TextBlock()
                txt.Text = fam_name
                txt.VerticalAlignment = VerticalAlignment.Center

                sp.Children.Add(chk)
                sp.Children.Add(txt)
                fam_item.Header = sp
                fam_item.Tag = (fam_id, src_doc)   # keep for possible selection
                cat_item.Items.Add(fam_item)
            self.tree.Items.Add(cat_item)

    def on_checkbox_changed(self, sender, e):
        """Enable Load button if at least one checkbox is checked."""
        self.load_btn.IsEnabled = self._any_checked()

    def _any_checked(self):
        """Return True if any family checkbox is checked."""
        for cat_item in self.tree.Items:
            for fam_item in cat_item.Items:
                header = fam_item.Header
                if isinstance(header, StackPanel):
                    chk = header.Children[0]   # first child is CheckBox
                    if chk.IsChecked:
                        return True
        return False

    def on_tree_selection(self, sender, e):
        item = self.tree.SelectedItem
        if item and item.Tag:
            # Single selection preview (no-op)
            self.preview_border.Child = self.no_preview_text

    def on_load_click(self, sender, e):
        """Collect all checked families and close window."""
        self.selected_families = []
        for cat_item in self.tree.Items:
            for fam_item in cat_item.Items:
                header = fam_item.Header
                if isinstance(header, StackPanel):
                    chk = header.Children[0]
                    if chk.IsChecked:
                        fam_id, src_doc = chk.Tag
                        self.selected_families.append((fam_id, src_doc))
        if self.selected_families:
            self.Close()

def run_browser(families_by_category):
    wnd = FamilyBrowserWindow(families_by_category)
    return wnd.selected_families

# ---------- Load families (batch) ----------
def load_families_from_project(selected_families):
    """Load one or more families into the current project. 
    If only one is loaded, prompt for placement."""
    if not selected_families:
        return

    loaded_families = []
    for family_id, source_doc in selected_families:
        source_family = source_doc.GetElement(family_id)
        if not source_family:
            continue

        fam_name = source_family.Name
        # Check if already exists
        existing = None
        for fam in DB.FilteredElementCollector(doc).OfClass(DB.Family):
            if fam.Name == fam_name:
                existing = fam
                break
        if existing:
            res = forms.alert("Family '{}' already exists. Overwrite?".format(fam_name),
                              yes=True, no=True, cancel=True)
            if res == "Yes":
                if not doc.Delete(existing.Id):
                    forms.alert("Could not delete existing family '{}'. Skipping.".format(fam_name))
                    continue
            elif res == "No":
                # Keep existing and use it later for placement (if needed)
                loaded_families.append(existing)
                continue
            else:
                continue

        # Copy family
        t = DB.Transaction(doc, "Copy Family from Project")
        t.Start()
        try:
            new_fam = copy_family_to_project(source_doc, source_family)
            if new_fam:
                t.Commit()
                loaded_families.append(new_fam)
            else:
                t.RollBack()
                forms.alert("Failed to copy family '{}'.".format(fam_name))
        except Exception as ex:
            t.RollBack()
            forms.alert("Error copying family '{}': {}".format(fam_name, ex))

    if not loaded_families:
        return

    # If only one family loaded, offer placement
    if len(loaded_families) == 1:
        target_family = loaded_families[0]
        symbols = list(target_family.GetFamilySymbolIds())
        if not symbols:
            forms.alert("Family '{}' loaded but has no types.".format(target_family.Name))
            return
        if len(symbols) == 1:
            uidoc.PostRequestForElementTypePlacement(doc.GetElement(symbols[0]))
        else:
            type_dict = {}
            for sym_id in symbols:
                sym = doc.GetElement(sym_id)
                type_name = sym.LookupParameter("Type Name").AsString()
                type_dict[type_name] = sym
            sel = forms.SelectFromList.show(
                sorted(type_dict.keys()),
                message='Select a Family Type',
                multiselect=False
            )
            if sel:
                uidoc.PostRequestForElementTypePlacement(type_dict[sel])
    else:
        forms.alert("{} families loaded successfully.".format(len(loaded_families)))

# ==================== MAIN ========================
if __name__ == "__main__":
    # 1. Pick the Revit project file
    rvt_path = forms.pick_file(
        file_ext="rvt",
        title="Select Revit Project (*.rvt) to browse families from"
    )
    if not rvt_path:
        sys.exit(0)

    # Convert string to ModelPath
    m_path = DB.ModelPathUtils.ConvertUserVisiblePathToModelPath(rvt_path)

    # 2. Open the source document (detached & discard worksets)
    open_opt = DB.OpenOptions()
    open_opt.DetachFromCentralOption = DB.DetachFromCentralOption.DetachAndDiscardWorksets

    try:
        source_doc = app.OpenDocumentFile(m_path, open_opt)
    except Exception as ex:
        forms.alert("Could not open the selected project:\n{}".format(ex))
        sys.exit(0)

    if not source_doc:
        forms.alert("Failed to open the selected project.")
        sys.exit(0)

    # 3. Collect families grouped by category
    families_by_category = {}
    collector = DB.FilteredElementCollector(source_doc).OfClass(DB.Family)
    for fam in collector:
        if not fam.IsEditable:   # only loadable families
            continue
        cat = fam.FamilyCategory
        cat_name = cat.Name if cat else "Uncategorized"
        families_by_category.setdefault(cat_name, []).append(
            (fam.Name, fam.Id, source_doc)
        )

    if not families_by_category:
        forms.alert("No loadable families found in the selected project.")
        source_doc.Close(False)
        sys.exit(0)

    # 4. Show browser
    selected = run_browser(families_by_category)

    # 5. Load selected families into current project
    if selected:
        load_families_from_project(selected)

    # 6. Close source document without saving
    source_doc.Close(False)